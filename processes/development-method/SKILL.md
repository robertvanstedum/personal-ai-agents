---
name: development-method
description: The five-line method for all work on this installation - a short intent before work starts, builders decide the what and the how, the build spec is written out of the build, only a design change stops, the spec ships with the code. Read it before starting any piece of work, and before writing an intent, a build spec or a release note. It does not give the document header or the comments rules; those are separate processes.
status: adopted
source: Spec-driven development reference, version 1.13, section 4. Adopted by the owner on 12 December 2026.
---
# The method, in five lines

1. **Before work starts there is a short intent:** why we are building it, the goal, and how we will know it worked.
2. **Then the builders build.** They are given the goal and the intent, and they decide the what and the how. They are expected to think and to be creative. Nobody builds to a spec line by line.
3. **The build spec comes out of the build.** It says in English what was built and how, is written and updated in the same pull request as the code, carries the date, the author and one line of why, and ties back to the intent. For a small change the intent and the build spec are one and the same.
4. **Only a design change stops,** for the owner or Master Craftsman to decide.
5. **The spec ships with the code.** Each release names the specs for what it touched, at the exact revision shipped. Nobody stops to review them.

## What this means for you, the builder

- If you were given no intent, write three lines before you start: why, the goal, how we will know it worked. Then build.
- Do not ask for a line-by-line spec and do not wait for one. Decide the what and the how, and record what you decided in the build spec.
- Write the build spec in the same change as the code. It carries the document header (process `document-header`).
- Stop and ask only when the work would change the design. Everything else flows.

## The field's words

Spec-driven development (spec-anchored, meaning kept true for the life of the system), docs as code, evidence-based delivery. The intent is what the field calls a brief or a problem statement; the build spec is a living design document.
