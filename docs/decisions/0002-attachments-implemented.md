# 0002: Implement attachments rather than remove them

## Context

`Attachment` exists as a model with no working feature behind it: no upload, download or delete endpoint, and no storage or scanning behind it. The choice was either finish it or remove the dead model.

## Decision

Implement it (Stage 6, F1). It is the one feature that exercises object storage, virus scanning and a background Celery job together, which the rest of the roadmap (notifications, export) also depends on.

## Consequences

- F1 needs a `StorageBackend` adapter (local default, S3-compatible first) and a ClamAV scan job before an uploaded file is servable, landing after the X1/X2 restructure so the adapter has a home.
- Until F1 ships, `Attachment` remains a model with no route; it is not listed as a capability in the README.
- Outcome: F1 shipped. Attachments are listed as Current in the README and `INTEGRATION.md`.
