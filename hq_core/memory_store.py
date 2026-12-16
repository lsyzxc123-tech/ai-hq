"""Signed append-only storage for the lesson store (G-P7-STORE, synthetic; not connected to anything operating).

hq_core/memory.py keeps lessons in memory and believes the `author` dict the caller passes. Here every addition and every
claim review is a line signed by that person's own key (hq_core/signed_log.py): the author is the signer, and the principal
the lesson is added as is built here from the signed id (an HQ human), never taken from the caller. Corrections are new
lines (supersedes/retracts) — nothing is rewritten.

An approval is carried by the same signature: a lesson naming `approved_by` is accepted only when that person is the signer
(and the lesson store then requires them to be an HQ approver). Someone else cannot name an approver on their own line.

Evidence is checked against the real records when a line is written. When the file is opened again the same lines are
replayed WITHOUT that check (the records may have been dropped since; the signed line already says what was verified then).
Keeping lessons that were refused out of the file is automatic: a refused entry (secret, instruction, bad evidence) is
never written, so the file never holds the text.
"""
from .memory import Memory
from .signed_log import SignedLog


class _Verifier:
    """The evidence check the lesson store asks. Off while the file is replayed, then the real one."""

    def __init__(self, real):
        self.real, self.replaying = real, True

    def __call__(self, ref):
        return True if self.replaying else self.real(ref)

    def __getattr__(self, name):                 # unit_of / retention_ms / recorded_at: only with the real check
        if name.startswith("__"):
            raise AttributeError(name)
        return None if self.replaying else getattr(self.real, name)

    def __deepcopy__(self, memo):
        return self


class MemoryStore(SignedLog):
    op = "lesson_entry"
    event = "lesson_entry"

    def __init__(self, path, instance, keys, approvers, verify, expected_head=None, on_append=None, chain_key=None, strict=False):
        self.approvers = tuple(approvers)
        self._verifier = _Verifier(verify)
        super().__init__(path, instance, keys, expected_head, on_append, chain_key, strict)

    @property
    def memory(self):
        return self.state

    def _fresh(self, replay):
        self._verifier.replaying = replay
        return Memory(self.approvers, self._verifier)

    def _loaded(self):
        self._verifier.replaying = False

    @staticmethod
    def _who(entry):
        if not isinstance(entry, dict) or entry.get("op") not in ("add", "review"):
            raise ValueError("entry must be an add or a review")
        who = entry.get("author" if entry["op"] == "add" else "reviewer")
        if not isinstance(who, str) or not who:
            raise ValueError("entry has no signer")
        if entry["op"] == "add":
            lesson = entry.get("lesson")
            by = lesson.get("approved_by") if isinstance(lesson, dict) else None
            if by is not None and by != who:      # the approval is part of the signed line: only the approver can sign it in
                raise ValueError("approved_by must be the signer: an approval nobody signed is not an approval")
        return who

    def _signer_of(self, entry):
        return self._who(entry)             # every line is signed

    def _entry_id(self, entry):
        return entry["lesson"]["lesson_id"] if entry["op"] == "add" else entry["lesson_id"]

    def _replay(self, target, entry):
        principal = {"id": self._who(entry), "kind": "human", "unit": "hq"}     # built from the signed id
        if entry["op"] == "add":
            return target.add(entry["lesson"], principal)
        target.review_claim(entry["lesson_id"], principal, entry["verdict"])
        return "stored"
