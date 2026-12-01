"""Parse scoped segment disclosures from immutable SEC XHTML snapshots."""

from __future__ import annotations

import hashlib
import re
import warnings
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from bs4.element import Tag

from .schemas import FactScope, NumericFact, ParsedFiling, SnapshotSpec, TextAnchor


_BLOCKS = {"div", "p", "h1", "h2", "h3", "h4", "h5", "h6"}
_REVENUE_CONCEPTS = {
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "SalesRevenueNet",
}
_METRIC_CONCEPTS = {
    "revenue": _REVENUE_CONCEPTS,
    "operating_income": {"OperatingIncomeLoss"},
}
_METRIC_LABELS = {
    "revenue": re.compile(r"(?:net\s+)?(?:revenue|revenues|sales):?", re.I),
    "operating_income": re.compile(r"operating income(?:\s*\((?:loss|losses)\))?:?", re.I),
}
_TOTAL_LABELS = {"total", "consolidated", "totalnetrevenue", "totaloperatingincome",
                 "totaloperatingsegments", "consolidatedoperatingincome", "segmentoperatingincome"}
_UNALLOCATED_LABELS = {"allother", "unallocated", "corporatenonsegment"}
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4,
    "may": 5, "jun": 6, "jul": 7, "aug": 8,
    "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_DATE_RE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|"
    r"Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|"
    r"Nov(?:ember)?|Dec(?:ember)?)\.?\s*(\d{1,2}),?\s*(20\d{2})\b",
    re.I,
)


def _local(tag: Tag) -> str:
    return (tag.name or "").rsplit(":", 1)[-1].lower()


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


def _key(value: str) -> str:
    normalized = value.replace("&", " and ")
    return re.sub(r"[^a-z0-9]", "", normalized.casefold())


def _attribute(tag: Tag, name: str, default: str = "") -> str:
    """BeautifulSoup's HTML parser lowercases attribute names."""
    return str(tag.attrs.get(name.lower(), default))


def _dates(text: str) -> list[date]:
    result = []
    for match in _DATE_RE.finditer(text):
        try:
            result.append(date(
                int(match[3]), _MONTHS[match[1][:3].lower()], int(match[2])
            ))
        except ValueError:
            continue
    return result


def _fiscal_label(end: date, snapshot: SnapshotSpec) -> str:
    """Align comparative dates to the issuer's registered fiscal year."""
    registered_end = date.fromisoformat(snapshot.fiscal_year_end)
    difference = round((registered_end - end).days / 365.2425)
    return f"FY{snapshot.fiscal_year - difference}"


def _number(text: str) -> Decimal | None:
    value = re.sub(r"\s+", "", text).replace("$", "").replace("−", "-")
    if value.startswith("(") and value.endswith(")"):
        value = "-" + value[1:-1]
    if not re.fullmatch(r"-?\d+(?:,\d{3})*(?:\.\d+)?", value):
        return None
    try:
        return Decimal(value.replace(",", ""))
    except InvalidOperation:
        return None


def _descendant(tag: Tag, name: str) -> Tag | None:
    return tag.find(lambda node: isinstance(node, Tag) and _local(node) == name)


@dataclass(frozen=True)
class Cell:
    start: int
    stop: int
    tag: Tag
    text: str


@dataclass(frozen=True)
class Header:
    start: int
    stop: int
    label: str
    period_end: date | None = None


def _rows(table: Tag) -> list[list[Cell]]:
    """Resolve physical columns without dropping blank or currency cells."""
    output = []
    spanning: dict[int, int] = {}
    for row in table.find_all("tr"):
        if row.find_parent("table") is not table:
            continue
        occupied = set(spanning)
        spanning = {
            column: count - 1
            for column, count in spanning.items() if count > 1
        }
        position = 0
        cells = []
        for tag in row.find_all(["td", "th"], recursive=False):
            width = int(tag.get("colspan", 1))
            height = int(tag.get("rowspan", 1))
            if not 1 <= width <= 200 or not 1 <= height <= 200:
                raise ValueError("Unsupported table colspan or rowspan.")
            while occupied.intersection(range(position, position + width)):
                position += 1
            cells.append(Cell(position, position + width, tag, _text(tag)))
            if height > 1:
                spanning.update({
                    column: height - 1
                    for column in range(position, position + width)
                })
            position += width
        output.append(cells)
    return output


def _headers(row: list[Cell], snapshot: SnapshotSpec) -> list[Header]:
    result = []
    for cell in row:
        found = _dates(cell.text)
        if len(found) == 1:
            result.append(Header(
                cell.start, cell.stop,
                _fiscal_label(found[0], snapshot), found[0],
            ))
        elif re.fullmatch(r"(?:FY\s*)?20\d{2}", cell.text, re.I):
            year = re.search(r"20\d{2}", cell.text)
            result.append(Header(cell.start, cell.stop, f"FY{year[0]}"))
    return result


def _segment(label: str, expected: list[str]) -> str | None:
    aliases = {_key(name): name for name in expected}
    candidate = aliases.get(_key(label))
    if candidate:
        return candidate
    stripped = re.sub(r"^total\s+", "", label, flags=re.I)
    candidate = aliases.get(_key(stripped))
    if candidate:
        return candidate
    if _key(label) in _TOTAL_LABELS | _UNALLOCATED_LABELS:
        return label
    return None


def _group_amount(
    row: list[Cell], header: Header,
) -> tuple[Decimal, str, list[Tag]] | None:
    selected = [
        cell for cell in row
        if cell.start < header.stop and header.start < cell.stop
    ]
    # Combining "$", "(", numeric digits and ")" preserves split negatives.
    raw = " ".join(cell.text for cell in selected if cell.text)
    amount = _number(raw)
    if amount is None:
        return None
    return amount, raw, [cell.tag for cell in selected]


def _resource_maps(soup: BeautifulSoup) -> tuple[dict, dict]:
    contexts, units = {}, {}
    for tag in soup.find_all(True):
        identifier = tag.get("id")
        if not identifier:
            continue
        if _local(tag) == "context":
            contexts[str(identifier)] = tag
        elif _local(tag) == "unit":
            units[str(identifier)] = tag
    return contexts, units


def _inline_check(
    cells: list[Tag],
    amount: Decimal,
    scale: int,
    segment: str,
    header: Header,
    snapshot: SnapshotSpec,
    contexts: dict,
    units: dict,
    metric: str,
) -> dict:
    inline = [
        tag for cell in cells
        for tag in cell.find_all(
            lambda node: isinstance(node, Tag) and _local(node) == "nonfraction"
        )
    ]
    if len(inline) != 1:
        return {"ixbrl_note": "Expected exactly one inline fact in this value group."}

    tag = inline[0]
    concept = _attribute(tag, "name")
    context_id = _attribute(tag, "contextref")
    result = {
        "ixbrl_concept": concept or None,
        "ixbrl_context_ref": context_id or None,
        "ixbrl_verified": False,
    }
    context = contexts.get(context_id)
    unit = units.get(_attribute(tag, "unitref"))
    if context is None or unit is None:
        return {**result, "ixbrl_note": "Inline context or unit is missing."}

    failures = []
    identifier = _descendant(context, "identifier")
    if identifier is None or _text(identifier).lstrip("0") != snapshot.cik.lstrip("0"):
        failures.append("issuer mismatch")

    members = [
        (_attribute(member, "dimension"), _text(member))
        for member in context.find_all(
            lambda node: isinstance(node, Tag) and _local(node) == "explicitmember"
        )
    ]
    typed = _descendant(context, "typedmember")
    result["ixbrl_dimension_member"] = (
        ";".join(f"{axis}={member}" for axis, member in sorted(members)) or None
    )
    segment_axis = any(
        axis.rsplit(":", 1)[-1] == "StatementBusinessSegmentsAxis"
        for axis, _ in members
    )
    matches_segment = any(
        _key(
            re.sub(
                r"(?:Segment)?Member$",
                "",
                member.rsplit(":", 1)[-1],
                flags=re.I,
            )
        )
        == _key(segment)
        for _, member in members
    )
    dimensions = {(axis.rsplit(":", 1)[-1], member.rsplit(":", 1)[-1]) for axis, member in members}
    operating = {("ConsolidationItemsAxis", "OperatingSegmentsMember")}
    corporate = {("ConsolidationItemsAxis", "CorporateNonSegmentMember")}
    label = _key(segment)
    scope = FactScope.UNKNOWN
    if label in _UNALLOCATED_LABELS:
        if dimensions == corporate or dimensions == operating:
            scope = FactScope.UNALLOCATED
    elif label in _TOTAL_LABELS:
        if not members and label not in {"totaloperatingsegments", "segmentoperatingincome"}:
            scope = FactScope.CONSOLIDATED
        elif dimensions == operating and not label.startswith("consolidated"):
            scope = FactScope.REPORTABLE_SEGMENTS_TOTAL
    elif segment_axis and matches_segment:
        if any(axis == "ProductOrServiceAxis" for axis, _ in dimensions):
            scope = FactScope.SEGMENT_COMPONENT
        else:
            scope = FactScope.REPORTABLE_SEGMENT
    if typed is not None:
        failures.append("typed dimensions are unsupported")
        scope = FactScope.UNKNOWN
    if scope == FactScope.UNKNOWN:
        failures.append("segment dimensions do not match the displayed row or column")
    result["scope"] = scope

    start_tag = _descendant(context, "startdate")
    end_tag = _descendant(context, "enddate")
    try:
        start = date.fromisoformat(_text(start_tag)) if start_tag else None
        end = date.fromisoformat(_text(end_tag)) if end_tag else None
    except ValueError:
        start, end = None, None

    if (
        start is None or end is None
        or not 350 <= (end - start).days + 1 <= 380
        or _fiscal_label(end, snapshot) != header.label
        or header.period_end is not None and end != header.period_end
    ):
        failures.append("inline duration does not match the fiscal header")
    else:
        result.update(period_start=start.isoformat(), period_end=end.isoformat())

    measures = unit.find_all(
        lambda node: isinstance(node, Tag) and _local(node) == "measure"
    )
    if (
        len(measures) != 1
        or _text(measures[0]).rsplit(":", 1)[-1] != "USD"
        or _descendant(unit, "divide") is not None
    ):
        failures.append("unsupported inline currency or compound unit")

    if concept.rsplit(":", 1)[-1] not in _METRIC_CONCEPTS[metric]:
        failures.append(f"unsupported {metric} concept")

    inline_value = _number(_text(tag))
    inline_scale = _attribute(tag, "scale", "0")
    inline_sign = _attribute(tag, "sign")
    transformation = _attribute(tag, "format").rsplit(":", 1)[-1].lower()
    if (
        inline_value is None
        or not re.fullmatch(r"-?\d{1,2}", inline_scale)
        or inline_sign not in {"", "-"}
        or inline_value < 0 and inline_sign == "-"
        or transformation not in {"", "num-dot-decimal", "numdotdecimal"}
    ):
        failures.append("unsupported inline numeric representation")
    else:
        normalized = inline_value.scaleb(int(inline_scale))
        if inline_sign == "-":
            normalized = -normalized
        if normalized != amount.scaleb(scale):
            failures.append("displayed and inline monetary values disagree")

    result["ixbrl_verified"] = not failures
    result["ixbrl_note"] = "; ".join(failures)
    return result


def _note_range(soup: BeautifulSoup, snapshot: SnapshotSpec) -> tuple[list[Tag], str]:
    elements = soup.find_all(True)
    start_pattern = re.compile(snapshot.note_locator.heading_pattern, re.I)
    stop_pattern = re.compile(
        snapshot.note_locator.end_heading_pattern or r"NOTE\s+\d+\b", re.I
    )
    headings = []
    for index, tag in enumerate(elements):
        if _local(tag) not in _BLOCKS:
            continue
        if tag.find(list(_BLOCKS | {"table"})):
            continue
        if any(
            _local(parent) in {"table", "a", "hidden", "header"}
            for parent in tag.parents if isinstance(parent, Tag)
        ):
            continue
        text = _text(tag)
        if 0 < len(text) <= 180 and start_pattern.match(text):
            headings.append((index, text))

    candidates = []
    for begin, heading in headings:
        end = None
        for index in range(begin + 1, len(elements)):
            tag = elements[index]
            if _local(tag) not in _BLOCKS or tag.find(list(_BLOCKS | {"table"})):
                continue
            text = _text(tag)
            if 0 < len(text) <= 180 and stop_pattern.match(text):
                end = index
                break
        if end is None:
            continue
        selected = elements[begin + 1:end]
        tables = [
            tag for tag in selected
            if _local(tag) == "table" and tag.find_parent("table") is None
        ]
        score = sum(
            any(keyword.casefold() in _text(table).casefold()
                for keyword in snapshot.note_locator.table_keywords)
            for table in tables
        )
        if score:
            candidates.append((score, selected, heading))
    if not candidates:
        raise ValueError(f"No bounded segment note with target tables: {snapshot.filing_id}")
    candidates.sort(key=lambda item: item[0], reverse=True)
    if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
        raise ValueError(f"Ambiguous segment note locator: {snapshot.filing_id}")
    _, selected, heading = candidates[0]
    return selected, heading


def _table_facts(
    table: Tag,
    snapshot: SnapshotSpec,
    heading: str,
    table_number: int,
    contexts: dict,
    units: dict,
) -> tuple[list[TextAnchor], list[NumericFact], list[str]]:
    rows = _rows(table)
    text = _text(table)
    unit_match = re.search(r"\bin\s+(millions|thousands)\b", text, re.I)
    if unit_match is None:
        return [], [], ["Skipped a table without an explicit supported unit."]
    scale = 6 if unit_match[1].lower() == "millions" else 3
    unit = f"USD_{unit_match[1].upper()}"
    expected = snapshot.note_locator.expected_segments

    anchors, facts, notices = [], [], []
    period_headers: list[Header] = []
    segment_headers: list[Header] = []
    source_column_labels: list[str] = []
    row_period: Header | None = None
    section_metric = None
    section_segment = None

    def emit(row_number: int, segment: str, header: Header, row: list[Cell], metric: str) -> None:
        grouped = _group_amount(row, header)
        if grouped is None:
            return
        amount, raw, tags = grouped
        inline = _inline_check(
            tags, amount, scale, segment, header, snapshot, contexts, units, metric,
        )
        source_label = segment
        if _key(segment) in _TOTAL_LABELS:
            if metric == "revenue":
                segment = "Total net revenue"
            elif inline.get("scope") == FactScope.CONSOLIDATED:
                segment = "Total operating income"
            elif inline.get("scope") == FactScope.REPORTABLE_SEGMENTS_TOTAL:
                segment = "Total operating segments"
        anchor_id = f"t_{table_number:03d}_r_{row_number:03d}_c_{header.start:03d}"
        period_text = (
            header.period_end.isoformat()
            if header.period_end else header.label
        )
        display_column = period_text if period_headers else (segment if metric == "revenue" else source_label)
        anchors.append(TextAnchor(
            anchor_id=anchor_id,
            filing_id=snapshot.filing_id,
            kind="table",
            section_title=heading,
            text=f"{segment if metric == 'revenue' else source_label} | {period_text} | {raw} | {unit_match[0]}",
            row_headers=[next((cell.text for cell in row if cell.text), "")],
            col_headers=[display_column],
            unit_hint=unit,
        ))
        inline.setdefault(
            "period_end",
            header.period_end.isoformat() if header.period_end else None,
        )
        facts.append(NumericFact(
            fact_id=f"{snapshot.filing_id}:{anchor_id}",
            filing_id=snapshot.filing_id,
            anchor_id=anchor_id,
            segment=segment,
            metric=metric,
            period_label=header.label,
            value=amount,
            unit=unit,
            scale=scale,
            sign=-1 if amount < 0 else 1,
            raw_text=raw,
            row_label=next((cell.text for cell in row if cell.text), ""),
            col_header=display_column,
            **inline,
        ))

    for row_number, row in enumerate(rows, 1):
        nonempty = [cell for cell in row if cell.text]
        if not nonempty:
            continue
        first = nonempty[0].text
        metric = next((name for name, pattern in _METRIC_LABELS.items() if pattern.fullmatch(first)), None)
        dates = _headers(row, snapshot)
        if len(dates) >= 2:
            period_headers = dates
            continue

        # NVIDIA's segment columns precede fiscal-year metric groups.
        columns = [
            Header(cell.start, cell.stop, name)
            for cell in nonempty
            if (name := _segment(cell.text, expected)) is not None
        ]
        if len(columns) >= 2 and not any(
            _number(cell.text) is not None for cell in nonempty
        ):
            segment_headers = columns
            source_column_labels = [cell.text for cell in nonempty]
            continue

        if segment_headers:
            found_dates = _dates(" ".join(cell.text for cell in nonempty))
            if len(found_dates) == 1:
                row_period = Header(
                    0, 0, _fiscal_label(found_dates[0], snapshot), found_dates[0]
                )
                continue
            if row_period is not None and metric is not None:
                for column in segment_headers:
                    emit(
                        row_number, column.label,
                        Header(
                            column.start, column.stop,
                            row_period.label, row_period.period_end,
                        ),
                        row, metric,
                    )
            continue

        segment = _segment(first, expected)
        # Some filings group rows by segment, with a metric on each populated row.
        if segment is not None and len(nonempty) == 1:
            section_segment = segment
            continue
        if metric is not None and len(nonempty) > 1 and section_segment and period_headers:
            for header in period_headers:
                emit(row_number, section_segment, header, row, metric)
            continue
        if metric is not None and len(nonempty) == 1:
            section_metric = metric
            section_segment = None
            continue
        if segment is None:
            if section_metric and (":" in first or re.search(r"operating|expenses|assets|geographic", first, re.I)):
                section_metric = None
            continue
        if section_metric and period_headers:
            for header in period_headers:
                emit(row_number, segment, header, row, section_metric)

    if facts and source_column_labels:
        anchors.append(TextAnchor(
            anchor_id=f"t_{table_number:03d}_columns",
            filing_id=snapshot.filing_id,
            kind="table",
            section_title=heading,
            text=" | ".join(source_column_labels),
            col_headers=source_column_labels,
        ))
    # Preserve reconciliation labels as evidence, without labeling operating
    # expense values as segment revenue.
    row_labels = [next((cell.text for cell in row if cell.text), "") for row in rows]
    reconciliation = [label for label in row_labels if re.search(r"\bunallocated\b", label, re.I)]
    if (reconciliation and any("segment operating income" in label.casefold() for label in row_labels)
            and any(label.casefold().startswith("consolidated ") for label in row_labels)):
        anchors.append(TextAnchor(
            anchor_id=f"t_{table_number:03d}_reconciliation",
            filing_id=snapshot.filing_id,
            kind="table",
            section_title=heading,
            text=" | ".join(reconciliation),
            row_headers=reconciliation,
        ))
    return anchors, facts, notices


def parse_snapshot(
    snapshot: SnapshotSpec,
    base_dir: Path | None = None,
) -> ParsedFiling:
    """Parse the registered note and fail explicitly on corrupt or ambiguous input."""
    path = Path(snapshot.html_path)
    if not path.is_absolute() and base_dir is not None:
        path = Path(base_dir) / path
    raw = path.read_bytes()
    actual_hash = hashlib.sha256(raw).hexdigest()
    if actual_hash != snapshot.content_sha256.lower():
        raise ValueError(f"Snapshot SHA-256 mismatch: {snapshot.filing_id}")

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(raw, "lxml", from_encoding="utf-8")

    selected, heading = _note_range(soup, snapshot)
    contexts, units = _resource_maps(soup)
    anchors, facts, notices = [], [], []
    paragraph_number = 0
    table_number = 0

    for tag in selected:
        if _local(tag) == "table" and tag.find_parent("table") is None:
            table_number += 1
            if tag.find("table") is not None:
                notices.append(f"Skipped nested table {table_number}.")
                continue
            table_anchors, table_values, table_notices = _table_facts(
                tag, snapshot, heading, table_number, contexts, units
            )
            anchors.extend(table_anchors)
            facts.extend(table_values)
            notices.extend(table_notices)
        elif _local(tag) in _BLOCKS and not tag.find(list(_BLOCKS | {"table"})):
            if any(
                _local(parent) in {"table", "hidden"}
                for parent in tag.parents if isinstance(parent, Tag)
            ):
                continue
            text = _text(tag)
            if len(text) < 25:
                continue
            paragraph_number += 1
            anchors.append(TextAnchor(
                anchor_id=f"p_{paragraph_number:03d}",
                filing_id=snapshot.filing_id,
                kind="paragraph",
                section_title=heading,
                text=text,
            ))

    if not facts:
        notices.append("No supported segment monetary facts were extracted from the registered note.")
    for fact in facts:
        if not fact.ixbrl_verified:
            notices.append(f"{fact.fact_id}: {fact.ixbrl_note}")

    return ParsedFiling(
        snapshot=snapshot,
        note_found=True,
        note_heading=heading,
        anchors=anchors,
        facts=facts,
        parse_warnings=notices,
        coverage={
            "anchors": len(anchors),
            "tables": table_number,
            "revenue_facts": sum(fact.metric == "revenue" for fact in facts),
            "operating_income_facts": sum(fact.metric == "operating_income" for fact in facts),
            # Retain the v0.1 revenue-only counter for consumers of stored reports.
            "ixbrl_verified": sum(fact.ixbrl_verified and fact.metric == "revenue" for fact in facts),
            "operating_income_ixbrl_verified": sum(
                fact.ixbrl_verified and fact.metric == "operating_income" for fact in facts
            ),
            "ixbrl_verified_total": sum(fact.ixbrl_verified for fact in facts),
        },
    )
