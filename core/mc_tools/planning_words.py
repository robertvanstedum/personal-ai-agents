"""What a planning read that found nothing tells the partner, the same for MC and CoS. No portal imports: both call this.

The working-files lookup is named as the next step only where it can work: production's policy did not have it, and
the old words sent MC to a tool it could not call (issue 1062).
"""

OPENS = ("The filed record opens README.md, NOW.md, PLAN.md, and Markdown (.md) or HTML (.html, .htm) under documents/ or "
         "handoffs/. Read the initiative with list set to documents to see what it holds and what can be opened.")
MISSING = ("That document is not on the main branch of the filed Planning repository. It may not be committed there yet, "
           "or its name may differ, so this does not show that it does not exist.")
# Codes after which the owner's working files may still have what was asked for.
_ELSEWHERE = {
    "planning_document_invalid": OPENS,
    "planning_document_type_unsupported": "That type of file cannot be opened here: PDF, images, Office and other files "
                                          "have no text this read can give. " + OPENS,
    "planning_document_not_text": "That document is not plain UTF-8 text, so it was not opened.",
    "planning_document_unreadable": "That page could not be read as HTML, so it was not opened.",
    "planning_file_too_large": "That document is larger than this read opens.",
    "planning_initiative_not_found": "The filed record has no such initiative. It may not be committed there yet.",
    "planning_not_regular_file": "That name is a link or a folder in the filed record, not a document.",
}
_HERE = {
    "planning_part_invalid": "part is a whole number from 1. Read the document without part to see how many it has.",
    "planning_part_not_found": "There is no such part. Read the document without part to see how many it has.",
}


def _next_step(tool, available):
    if available is None:
        return (f"If {tool} is among your tools, look in the owner's working files with it (find, then open) before "
                "telling the owner it is not available.")
    if available:
        return (f"The owner's working files may hold it: call {tool} (find, then open) before telling the owner it is "
                "not available.")
    return "Tell the owner what you could not open and why; the working files cannot be looked up from here."


def missing(tool, available):
    """The words for a document that is not in the filed record. ``available``: can this caller use ``tool``; None: not known."""
    return MISSING + " " + _next_step(tool, available)


def refused(code, tool, available):
    """The words for a refused read, or None for a code that has none here."""
    if code in _ELSEWHERE:
        return _ELSEWHERE[code] + " " + _next_step(tool, available)
    return _HERE.get(code)
