"""Arrange existing Markdown blocks for the developer site without editing source files."""
import re

BOUNDARY = re.compile(r'^ {0,3}(`{3,}|~{3,})([^\n]*)|^(#{1,2})[ \t]+(.+)$', re.MULTILINE)
HISTORY = re.compile(
    r'(?:(?:[IVXLCDM]+|\d+)\.\s+)?'
    r'(?:Amendments?(?: Process| — [\d.]+)?|Consequential Amendments \(same architectural arc\)|'
    r'(?:Revision|Version) History|Change Notes)',
    re.IGNORECASE,
)
QUOTE = re.compile(r'^>[^\n]*(?:\n>[^\n]*)*\n?', re.MULTILINE)
REVISION = re.compile(r'^>\s*(?:\*\*)?v?\d+\.\d+(?:\.\d+)?\s+\(\d{4}-\d{2}-\d{2}\)', re.MULTILINE)
# Contextual notes whose subject can be identified from their source text.
CONTEXTUAL_NOTES = {
    'SOP-DB-004': ('> §VII and §VIII record', 'VII. History, Versioned Interpretation and Compatibility'),
}


def insert_notes(section, notes):
    heading_end = (section + '\n').index('\n', section.index('## '))
    return section[:heading_end] + '\n\n' + '\n'.join(notes).rstrip('\n') + '\n\n' + section[heading_end:].lstrip('\n')


def arrange_document(body, document_id):
    sections = []
    fenced = []
    fence = ''
    fence_start = 0
    for match in BOUNDARY.finditer(body):
        marker, tail, level, heading = match.groups()
        if marker:
            if not fence:
                fence = marker
                fence_start = match.start()
            elif marker.startswith(fence) and not tail.strip():
                fence = ''
                fenced.append((fence_start, match.end()))
        elif not fence and level == '##':
            # Keep the preceding thematic break with its section.
            separator = re.search(r'(?m)^---[ \t]*\n[ \t\n]*\Z', body[:match.start()])
            sections.append((separator.start() if separator else match.start(), heading.strip()))

    if not sections:
        return body

    preamble = body[:sections[0][0]]
    content, history, revision_notes, contextual_notes = [], [], [], []
    context = CONTEXTUAL_NOTES.get(document_id)

    def move_preamble_quote(match):
        quote = match[0]
        if any(start <= match.start() < end for start, end in fenced):
            return quote
        if REVISION.search(quote) or (document_id == 'SPEC-OPS-004' and quote.startswith('> [!NOTE]\n> Renumbered from ')):
            revision_notes.append(quote)
            return ''
        if context and context[0] in quote:
            contextual_notes.append(quote)
            return ''
        return quote

    preamble = QUOTE.sub(move_preamble_quote, preamble)
    for (start, heading), (end, _) in zip(sections, sections[1:] + [(len(body), '')]):
        block = body[start:end]
        if context and heading == context[1] and contextual_notes:
            block = insert_notes(block, contextual_notes)
            contextual_notes.clear()
        (history if HISTORY.fullmatch(heading) else content).append(block)

    # If a contextual target is renamed, keep the original note in its original position.
    if contextual_notes:
        return body
    if revision_notes:
        if history:
            history[0] = insert_notes(history[0], revision_notes)
        else:
            history.append(insert_notes('## Revision History', revision_notes))
    if ''.join([preamble, *content, *history]) == body:
        return body
    return '\n\n'.join(block.strip('\n') for block in (preamble, *content, *history)) + '\n'
