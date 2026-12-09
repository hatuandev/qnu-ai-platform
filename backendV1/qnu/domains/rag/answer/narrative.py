"""Reading order for already retrieved, cited source blocks; no source expansion."""

from qnu.domains.rag.answer.schemas import EvidenceSource


def continuation_supports(sources: list[EvidenceSource]) -> dict[str, list[str]]:
    """Complete a clipped leading line using its immediately preceding cited line."""
    blocks, first = {}, {}
    for source in sources:
        if source.kind == "table":
            continue
        for passage in source.source_passages:
            ref, pos = passage["citation"], passage.get("position", "")
            if ref not in source.citations or not pos.isdecimal():
                continue
            identity = (
                source.document_id,
                source.version_id,
                source.publication_decision_id,
                ref.split(":", 1)[0],
            )
            key = (*identity, int(pos))
            blocks.setdefault(key, []).append((source.evidence_id, passage["text"]))
            if source.evidence_id not in first or key[-1] < first[source.evidence_id][0][-1]:
                first[source.evidence_id] = (key, passage["text"])
    supports = {}
    for owner, (key, text) in first.items():
        if not text.strip() or not text.lstrip()[0].islower():
            continue
        before = blocks.get((*key[:-1], key[-1] - 1), [])
        parents = [
            eid
            for eid, previous in before
            if eid != owner and previous.strip() and previous.rstrip()[-1] not in ".!?;:"
        ]
        if parents:
            supports[owner] = list(dict.fromkeys(parents))
    return supports


def complete_citations(statements, sources):
    supports = continuation_supports(sources)
    for statement in statements:
        ids = list(statement.evidence_ids)
        for eid in ids:
            ids.extend(parent for parent in supports.get(eid, []) if parent not in ids)
        statement.evidence_ids = ids
    return statements


def reading_joins(sources: list[EvidenceSource]) -> list[dict]:
    """Expose split sentences across non-contiguous chunks without repeating middle lines.

    Merges contiguous continuation chains (E1 -> E2 -> E3) into a single unbroken span
    and omits chains whose items already appear strictly back-to-back in ``sources``
    (since ``evidence`` + ``reading`` already present them in exact reading order).
    """
    by_id = {source.evidence_id: source for source in sources}
    order_index = {source.evidence_id: idx for idx, source in enumerate(sources)}
    edges: dict[str, str] = {}
    has_parent: set[str] = set()
    for child, parents in continuation_supports(sources).items():
        if len(parents) != 1:
            continue
        parent = parents[0]
        if parent in edges:
            continue
        left = by_id[parent].source_passages[-1]
        right = by_id[child].source_passages[0]
        if (
            not left.get("position", "").isdecimal()
            or not right.get("position", "").isdecimal()
            or int(left["position"]) + 1 != int(right["position"])
            or left["citation"].split(":", 1)[0] != right["citation"].split(":", 1)[0]
        ):
            continue
        edges[parent] = child
        has_parent.add(child)

    joins: list[dict] = []
    visited: set[str] = set()
    for start in edges:
        if start in has_parent or start in visited:
            continue
        chain = [start]
        visited.add(start)
        cur = start
        while cur in edges and edges[cur] not in visited:
            nxt = edges[cur]
            chain.append(nxt)
            visited.add(nxt)
            cur = nxt
        # If every chunk in the chain is already immediately consecutive in the
        # emitted evidence list, reading_order already links them without duplicating text.
        if all(
            order_index[chain[i]] + 1 == order_index[chain[i + 1]]
            for i in range(len(chain) - 1)
        ):
            continue
        head_text = by_id[chain[0]].source_passages[-1]["text"].rsplit(". ", 1)[-1].strip()
        parts = [head_text]
        for eid in chain[1:]:
            parts.append(by_id[eid].source_passages[0]["text"].strip())
        text = " ".join(p for p in parts if p)
        max_len = 600 if len(chain) == 2 else 1200
        if len(text) <= max_len:
            joins.append({"ids": chain, "text": text})
    return joins


def reading_order(sources: list[EvidenceSource]) -> list[list[str]]:
    """Verified contiguous runs by evidence ID only; text stays in each evidence item."""
    buckets = {}
    for source in sources:
        if source.kind == "table":
            continue
        for passage in source.source_passages:
            ref, position = passage["citation"], passage.get("position", "")
            if ref not in source.citations or not position.isdecimal():
                continue
            identity = (
                source.document_id,
                source.version_id,
                source.publication_decision_id,
                ref.split(":", 1)[0],
            )
            blocks = buckets.setdefault(identity, {})
            index = int(position)
            block = blocks.setdefault(index, {"citation": ref, "text": passage["text"], "ids": []})
            if block["citation"] != ref or block["text"] != passage["text"]:
                # Never expose an inferred relation for inconsistent source maps.
                return []
            if source.evidence_id not in block["ids"]:
                block["ids"].append(source.evidence_id)
    groups, current, previous = [], [], None
    for blocks in buckets.values():
        for index, block in sorted(blocks.items()):
            if previous is None or index != previous + 1:
                if len(current) > 1:
                    groups.append(current)
                current = []
            current = list(dict.fromkeys([*current, *block["ids"]]))
            previous = index
        if len(current) > 1:
            groups.append(current)
        current, previous = [], None
    return groups
