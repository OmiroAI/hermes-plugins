"""Content-only Google Docs requests; never a generic Google API proxy."""
import json
from .registry import Denied, Uncertain

# Docs v1 content requests. Comment/notification operations intentionally excluded:
# content authority does not authorize external sends or permission mutations.
CONTENT_REQUESTS = frozenset('''replaceAllText insertTable deleteDropdownDefinition
updateSectionStyle createFooter insertPageBreak createFootnote createHeader replaceImage
updateTableColumnProperties deleteTab insertRichLink updateNamedStyle updateTextStyle
insertSectionBreak mergeTableCells replaceNamedRangeContent deleteHeader deleteTableColumn
deleteTableRow insertDropdown updateDocumentStyle insertInlineImage
updateDropdownDefinitionProperties deleteContentRange acceptSuggestion deleteSuggestion
updateParagraphStyle addDocumentTab updateDocumentTabProperties pinTableHeaderRows
deleteNamedRange updateTableCellStyle createNamedRange createDropdownDefinition
updateTableRowStyle deleteFooter insertTableColumn deletePositionedObject insertDate
deleteParagraphBullets createParagraphBullets insertTableRow insertText unmergeTableCells
rejectSuggestion insertPerson updateDropdownProperties'''.split())


def content_batch(body):
    try:
        batch = json.loads(body)
    except (ValueError, TypeError):
        raise Denied('Content edits require a JSON batch.') from None
    if not isinstance(batch, dict) or set(batch) != {'revision_id', 'requests'}:
        raise Denied('Only revision_id and content requests are accepted.')
    revision, requests = batch['revision_id'], batch['requests']
    if not isinstance(revision, str) or not revision:
        raise Denied('Read the document revision before editing.')
    if not isinstance(requests, list) or not 1 <= len(requests) <= 100:
        raise Denied('Content batch requires one to 100 requests.')
    for request in requests:
        if not isinstance(request, dict) or len(request) != 1:
            raise Denied('Each content request needs one operation.')
        name, value = next(iter(request.items()))
        if name not in CONTENT_REQUESTS or not isinstance(value, dict):
            raise Denied('Only document-content requests are allowed.')
    return revision, requests


def bounded_document(document):
    if len(json.dumps(document)) > 120000:
        raise Uncertain('Document structure exceeds output limit.')
    return document


def text_content(nodes):
    for node in nodes:
        for element in node.get('paragraph', {}).get('elements', []):
            if 'textRun' in element:
                yield element['textRun'].get('content', '')
            elif 'person' in element:
                yield element['person'].get('personProperties', {}).get('name', '')
            elif 'richLink' in element:
                yield element['richLink'].get('richLinkProperties', {}).get('title', '')
        for row in node.get('table', {}).get('tableRows', []):
            for cell in row.get('tableCells', []):
                yield from text_content(cell.get('content', []))
        yield from text_content(node.get('tableOfContents', {}).get('content', []))


def document_sections(document):
    tabs = document.get('tabs')
    if tabs:
        for tab in tabs:
            yield tab.get('documentTab', {})
            yield from document_sections({'tabs': tab.get('childTabs', [])})
    elif document.get('body'):
        yield document


def extract_text(document):
    sections = list(document_sections(document))
    if not sections:
        raise Uncertain('Document contains no readable body or tabs.')
    chunks = []
    for section in sections:
        chunks.extend(text_content(section.get('body', {}).get('content', [])))
        for key in ('headers', 'footers', 'footnotes'):
            for segment in section.get(key, {}).values():
                chunks.extend(text_content(segment.get('content', [])))
    return ''.join(chunks)


def imported_sources(requests):
    """Identify content imports whose source needs its own scope check."""
    from urllib.parse import urlparse, parse_qs
    import re
    targets = []
    for request in requests:
        name, value = next(iter(request.items()))
        if name not in {"insertInlineImage", "replaceImage", "insertRichLink"}:
            continue
        uri = value.get("uri")
        if not isinstance(uri, str):
            raise Denied("Imported content requires an approved Drive source URL.")
        parsed = urlparse(uri)
        if parsed.scheme != "https" or parsed.hostname not in {"drive.google.com", "docs.google.com"} or parsed.username or parsed.port:
            raise Denied("Imported content must come from an approved Drive source.")
        match = re.search(r"/d/([A-Za-z0-9_-]+)(?:/|$)", parsed.path)
        target = match.group(1) if match else parse_qs(parsed.query).get("id", [""])[0]
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", target):
            raise Denied("Imported Drive source ID is missing.")
        targets.append(target)
    return targets
