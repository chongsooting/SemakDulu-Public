# Architecture

SemakDulu uses synthetic supplier messages, invoice evidence, and trusted contacts. The Reader extracts claims. Backend rules validate evidence, place holds, and decide eligibility for the manual payment list and generic bulk-payment CSV.

A clerk records a simulated callback through an existing trusted contact. A different authorised owner must approve the exact verified request version before the backend can update the vendor account and release the applicable hold. Relevant state changes invalidate saved payment outputs.

The simulated MyInvois account field supplies comparison evidence. An absent field is marked unavailable. Matching invoice evidence alone cannot authorise a new account.

Audit events form a hash chain. The prototype can detect edits within the retained chain and has no external audit anchor. It uses local demo authentication and does not control bank transfers.

See the [main README](../README.md) for setup and `/docs` on the running server for the interactive API reference.
