from __future__ import annotations

import io
import re
import tempfile
import zipfile
from collections.abc import Iterable
from html import escape
from typing import Any


def _column_name(index: int) -> str:
    label = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        label = chr(65 + remainder) + label
    return label


def _worksheet(
    headers: list[str], records: Iterable[dict[str, Any]]
) -> str:
    def cell(reference: str, value: Any, *, header: bool = False) -> str:
        style = ' s="1"' if header else ""
        if isinstance(value, bool):
            return f'<c r="{reference}" t="b"{style}><v>{int(value)}</v></c>'
        if isinstance(value, int):
            return f'<c r="{reference}"{style}><v>{value}</v></c>'
        text = escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", str(value or "")), quote=True)
        return (
            f'<c r="{reference}" t="inlineStr"{style}>'
            f'<is><t xml:space="preserve">{text}</t></is></c>'
        )

    xml_rows: list[str] = []
    def render_row(row_number: int, values: dict[str, Any], *, header: bool = False) -> str:
        cells = "".join(
            cell(f"{_column_name(index)}{row_number}", values.get(key, ""), header=header)
            for index, key in enumerate(headers, start=1)
        )
        return f'<row r="{row_number}">{cells}</row>'

    xml_rows.append(render_row(1, dict(zip(headers, headers, strict=True)), header=True))
    for row_number, values in enumerate(records, start=2):
        xml_rows.append(render_row(row_number, values))
    final_row = len(xml_rows)
    last_column = _column_name(len(headers))
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:{last_column}{final_row}"/>'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        '</sheetView></sheetViews>'
        f'<sheetData>{"".join(xml_rows)}</sheetData>'
        f'<autoFilter ref="A1:{last_column}{final_row}"/>'
        '</worksheet>'
    )


def create_workbook(
    basket_records: list[dict[str, Any]], catalog_records: list[dict[str, Any]]
) -> bytes:
    sheets = [
        (
            "Basket Records",
            ["basket_id", "member_number", "purchase_date", "item", "quantity", "record_source"],
            basket_records,
        ),
        (
            "RAG Product Catalog",
            [
                "product_name",
                "brand",
                "variant",
                "category",
                "subcategory",
                "pack_sizes",
                "keywords",
                "cross_sell",
                "stock",
                "active",
            ],
            catalog_records,
        ),
    ]
    content_types = [
        f'<Override PartName="/xl/worksheets/sheet{index}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for index in range(1, len(sheets) + 1)
    ]
    names = [name for name, _, _ in sheets]
    with io.BytesIO() as output:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as workbook:
            workbook.writestr(
                "[Content_Types].xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/xl/workbook.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                '<Override PartName="/xl/styles.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                f'{"".join(content_types)}</Types>',
            )
            workbook.writestr(
                "_rels/.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                "</Relationships>",
            )
            workbook.writestr(
                "xl/workbook.xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                f'<sheets>{"".join(f"<sheet name={chr(34)}{escape(name, quote=True)}{chr(34)} sheetId={chr(34)}{index}{chr(34)} r:id={chr(34)}rId{index}{chr(34)}/>" for index, name in enumerate(names, 1))}</sheets>'
                "</workbook>",
            )
            workbook.writestr(
                "xl/_rels/workbook.xml.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                + "".join(
                    f'<Relationship Id="rId{index}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{index}.xml"/>'
                    for index in range(1, len(sheets) + 1)
                )
                + f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                + "</Relationships>",
            )
            workbook.writestr(
                "xl/styles.xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
                '<font><b/><color rgb="FFFFFFFF"/><sz val="11"/><name val="Calibri"/></font></fonts>'
                '<fills count="3"><fill><patternFill patternType="none"/></fill>'
                '<fill><patternFill patternType="gray125"/></fill>'
                '<fill><patternFill patternType="solid"><fgColor rgb="FF315C40"/><bgColor indexed="64"/></patternFill></fill></fills>'
                '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
                '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
                '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/></cellXfs>'
                '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
                "</styleSheet>",
            )
            for index, (name, headers, records) in enumerate(sheets, 1):
                workbook.writestr(
                    f"xl/worksheets/sheet{index}.xml",
                    _worksheet(headers, records),
                )
        return output.getvalue()


def main() -> None:
    from pathlib import Path

    from basket_app.database import BasketDatabase

    data_directory = Path(__file__).resolve().parent / "data"
    with tempfile.TemporaryDirectory(prefix="basket-workbook-") as directory:
        database = BasketDatabase(Path(directory) / "export.sqlite3")
        basket_report = database.import_csv(data_directory / "Supermarket_dataset_PAI_augmented.csv")
        catalog_report = database.import_rag_catalog(data_directory / "RAG_grocery_products.csv")
        workbook = create_workbook(database.excel_records(), database.catalog_products(limit=500))
    output = data_directory / "Market_Basket_and_RAG_Data.xlsx"
    output.write_bytes(workbook)
    print(
        f"Created {output}: {basket_report['unique_basket_items']} aggregated basket items "
        f"from {basket_report['cleaned_rows']} source rows "
        f"({basket_report['duplicate_rows_aggregated']} repeated rows aggregated), "
        f"{catalog_report['imported_products']} RAG products."
    )


if __name__ == "__main__":
    main()
