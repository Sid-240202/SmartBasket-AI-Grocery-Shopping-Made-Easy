from __future__ import annotations

import csv
import io
import re
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse


def _column_index(reference: str) -> int:
    letters = re.match(r"[A-Z]+", reference)
    if not letters:
        raise ValueError(f"Invalid spreadsheet cell reference: {reference}")
    index = 0
    for character in letters.group():
        index = index * 26 + ord(character) - ord("A") + 1
    return index - 1


def _xlsx_rows(source: bytes) -> list[list[str]]:
    ns = {
        "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "rel": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "package": "http://schemas.openxmlformats.org/package/2006/relationships",
    }
    with zipfile.ZipFile(io.BytesIO(source)) as workbook:
        root = ET.fromstring(workbook.read("xl/workbook.xml"))
        relationships = ET.fromstring(workbook.read("xl/_rels/workbook.xml.rels"))
        targets = {
            entry.attrib["Id"]: entry.attrib["Target"]
            for entry in relationships.findall("package:Relationship", ns)
        }
        first_sheet = root.find("main:sheets/main:sheet", ns)
        if first_sheet is None:
            raise ValueError("The Excel workbook does not contain a worksheet.")
        target = targets.get(first_sheet.attrib[f"{{{ns['rel']}}}id"])
        if not target:
            raise ValueError("The first Excel worksheet could not be located.")
        sheet_path = (Path("xl") / target).as_posix()
        if target.startswith("/"):
            sheet_path = target.lstrip("/")
        if sheet_path.startswith("xl/../"):
            sheet_path = sheet_path.replace("xl/../", "", 1)

        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in workbook.namelist():
            strings = ET.fromstring(workbook.read("xl/sharedStrings.xml"))
            shared_strings = [
                "".join(part.text or "" for part in item.findall(".//main:t", ns))
                for item in strings.findall("main:si", ns)
            ]
        sheet = ET.fromstring(workbook.read(sheet_path))
        rows: list[list[str]] = []
        for row in sheet.findall(".//main:sheetData/main:row", ns):
            cells: list[str] = []
            for cell in row.findall("main:c", ns):
                position = _column_index(cell.attrib["r"])
                while len(cells) <= position:
                    cells.append("")
                value = cell.find("main:v", ns)
                inline = cell.find("main:is", ns)
                if inline is not None:
                    cells[position] = "".join(
                        part.text or "" for part in inline.findall(".//main:t", ns)
                    )
                elif value is not None and value.text:
                    raw = value.text
                    if cell.attrib.get("t") == "s":
                        try:
                            cells[position] = shared_strings[int(raw)]
                        except (ValueError, IndexError) as error:
                            raise ValueError("The Excel workbook has an invalid shared string.") from error
                    else:
                        cells[position] = raw
            rows.append(cells)
        return rows


def google_sheet_csv_url(source: str) -> str:
    parsed = urlparse(source)
    if parsed.hostname != "docs.google.com" or not parsed.path.startswith("/spreadsheets/"):
        return source
    match = re.match(r"/spreadsheets/(?:u/\d+/)?d/(e/)?([A-Za-z0-9_-]+)(?:/|$)", parsed.path)
    if not match:
        raise ValueError("Google Sheets URL does not include a spreadsheet ID.")
    published, sheet_id = match.groups()
    params = {"output" if published else "format": "csv"}
    query = parse_qs(parsed.query)
    gid = parse_qs(parsed.fragment).get("gid", query.get("gid", []))
    if gid and re.fullmatch(r"\d+", gid[0]):
        params["gid"] = gid[0]
    if query.get("resourcekey") and not published:
        params["resourcekey"] = query["resourcekey"][0]
    path = f"e/{sheet_id}/pub" if published else f"{sheet_id}/export"
    return f"https://docs.google.com/spreadsheets/d/{path}?{urlencode(params)}"


def read_google_catalog(source: str) -> list[dict[str, str]]:
    url = urlparse(source)
    if url.scheme != "https" or url.hostname != "docs.google.com" or not url.path.startswith("/spreadsheets/"):
        raise ValueError("Set GOOGLE_SHEET_URL to the HTTPS link for your Google spreadsheet.")
    try:
        return read_tabular_source(source, max_bytes=5 * 1024 * 1024)
    except OSError as error:
        raise RuntimeError("Google Sheets did not provide a readable CSV. Check the sheet’s sharing settings.") from error


def read_tabular_source(source: str | Path, *, max_bytes: int | None = None) -> list[dict[str, str]]:
    """Read CSV or first-sheet XLSX data, including published Google Sheets CSVs."""
    location = str(source)
    if urlparse(location).scheme in {"http", "https"}:
        url = google_sheet_csv_url(location)
        request = urllib.request.Request(url, headers={"User-Agent": "BasketAnalytics/1.0"})
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read(max_bytes + 1) if max_bytes is not None else response.read()
        if max_bytes is not None and len(payload) > max_bytes:
            raise ValueError("The Google Sheets export must be 5 MiB or smaller.")
        if urlparse(url).path.lower().endswith(".xlsx"):
            rows = _xlsx_rows(payload)
        else:
            text = payload.decode("utf-8-sig")
            rows = list(csv.reader(io.StringIO(text)))
    else:
        path = Path(location)
        if path.suffix.casefold() == ".xlsx":
            rows = _xlsx_rows(path.read_bytes())
        else:
            with path.open("r", encoding="utf-8-sig", newline="") as file:
                rows = list(csv.reader(file))
    if not rows:
        raise ValueError("The data source is empty.")
    headers = [header.strip() for header in rows[0]]
    if not any(headers):
        raise ValueError("The data source does not have a header row.")
    normalized_headers = [header or f"column_{index + 1}" for index, header in enumerate(headers)]
    return [
        {
            normalized_headers[index]: values[index].strip() if index < len(values) else ""
            for index in range(len(normalized_headers))
        }
        for values in rows[1:]
        if any(value.strip() for value in values)
    ]


def normalized_fields(record: dict[str, Any]) -> dict[str, str]:
    return {
        re.sub(r"\s+", " ", key.strip().casefold()): str(value or "").strip()
        for key, value in record.items()
    }

