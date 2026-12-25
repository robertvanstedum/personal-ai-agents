---
name: code-comments
description: The six rules for comments in code on this installation - each file opens with what it is for and the spec it implements, each public function and tool says what it guarantees and refuses, comment the why and never the what, tool descriptions are interface, departures are marked, a comment is a claim. Read it before writing or changing any code file, tool description or database function, and when reviewing one. It is not for documents (see document-header).
status: candidate
source: Spec-driven development reference, version 1.13 candidate, section 20.
---
# Comments in the code

**Why.** The spec says what a release is for. A comment says why this line is the way it is, at the place where the next reader will need it. That reader is now usually an agent, and an agent reads the code far more often than it reads the spec. For a tool or an action, the description is all an agent has when it decides whether to use it.

## The rules

1. **Each file opens with what it is for and what it serves:** one or two lines, and the spec section or case ID it implements.
2. **Each public function, database function and tool says what it guarantees, what it refuses, and what a caller must not assume.**
3. **Comment the why, never the what.** A constraint, a choice between alternatives, a consequence that is not obvious, the fault a line prevents. A comment that restates the line is noise.
4. **Anything an agent reads to choose an action is part of the interface.** The description of a tool, an action, a kind of thing or a field says when to use it, when not to, and what it changes. It is reviewed like code.
5. **A departure from the spec is marked where it happens,** with the word `Departs` and where it was ruled. This is the `Departs` line of the document header carried into the code.
6. **A comment is a claim.** A stale or wrong comment is a defect. A change that alters behaviour updates its comments in the same commit, and the reviewer checks comments against the code.

## What does not go in comments

History (the repository keeps it), authors' names, code that has been commented out, and anything private: no secrets, no personal data, no client, employer or recruiter names. The code repository is public.

## The check

At review, a reader who did not write the change opens one changed file and answers from the comments alone: what is this for, what must not break, and where is its spec. If they cannot, the change goes back. This is one more question for the non-author reader, not a new review stage.

## Where it applies

New and changed code. Old code is commented when it is next touched. No sweep of the existing code is asked for.

## The field's words

*Docstring* (the comment at the head of a function), *interface documentation*, *tool description* (what an agent reads to choose a tool), *docs as code* (documentation kept and reviewed with the code).
