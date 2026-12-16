import json
import sys
from importlib.metadata import packages_distributions, version

import pypdfium2
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling_core.types.doc import (
    CodeItem,
    DocItemLabel,
    FormulaItem,
    TableItem,
    TextItem,
)

source, target, formulas = sys.argv[1], sys.argv[2], sys.argv[3] == "formulas"
max_pages = int(sys.argv[4]) if len(sys.argv) > 4 else None
pages = len(pypdfium2.PdfDocument(source))
extractor = f"docling {version(packages_distributions()['docling'][0])}"
if max_pages is not None and pages > max_pages:
    with open(target, "w") as written:
        json.dump({"extractor": extractor, "pages": pages, "blocks": []}, written)
    sys.exit()
converter = DocumentConverter(
    format_options={
        InputFormat.PDF: PdfFormatOption(
            pipeline_options=PdfPipelineOptions(do_formula_enrichment=formulas)
        )
    }
)
document = converter.convert(source).document
blocks = []
for item, _ in document.iterate_items():
    if isinstance(item, TableItem):
        rows = [[cell.text for cell in row] for row in item.data.grid]
        blocks.append({"kind": "table", "rows": rows})
    elif isinstance(item, FormulaItem):
        blocks.append({"kind": "formula", "text": item.text})
    elif isinstance(item, CodeItem):
        blocks.append({"kind": "code", "text": item.text})
    elif isinstance(item, TextItem) and item.label not in (
        DocItemLabel.PAGE_HEADER,
        DocItemLabel.PAGE_FOOTER,
    ):
        blocks.append({"kind": "text", "text": item.text})
with open(target, "w") as written:
    json.dump({"extractor": extractor, "pages": pages, "blocks": blocks}, written)
