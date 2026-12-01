# 0001. Record architecture decisions

- Status: Accepted
- Date: 2026-12-01

## Context

The project is built over several months. Decisions made early must still be explainable later: at the course defense, in job interviews, and during future maintenance. Without a written record, the reasons behind a choice are lost and the choice is either kept blindly or changed without understanding the trade-offs.

## Decision

Significant architecture decisions are recorded as Architecture Decision Records (ADRs) in `docs/adr/`, one file per decision, numbered sequentially (`NNNN-short-title.md`).

An accepted ADR is not changed in substance. Editorial fixes (typos, wording, and factual corrections that do not change the decision) are allowed. When the decision itself changes, a new ADR supersedes it, and the old ADR's status becomes `Superseded by NNNN`.

## Consequences

**Positive**

- The reasoning behind each decision is preserved next to the code.
- The history of decisions, including reversed ones, stays visible.
- New contributors (and the owner, later) can learn the architecture by reading a short list of files.

**Negative**

- Writing an ADR takes time for each significant decision.
- The records are only useful if they are kept up to date.

## Alternatives considered

- Decisions only in commit messages: hard to find, and spread across history.
- A single design document edited in place: loses the history of why decisions changed.
- No written record: reasons are forgotten.
