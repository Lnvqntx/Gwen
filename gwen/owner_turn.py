"""The owner's latest message and what Gwen did on the phone while answering it.

discord_bot and the terminal loop set one OwnerTurn per owner message. Hands uses it to
decide whether a send was worded by the owner. Nothing here is ever logged.
"""
import re
from contextvars import ContextVar
from dataclasses import dataclass, field

owner_turn = ContextVar("owner_turn", default=None)
QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})


def normalise(text):
    return " ".join(text.translate(QUOTES).split()).casefold()


@dataclass
class OwnerTurn:
    message: str
    # (package, label) of elements tapped this turn, and (package, text) typed this turn.
    tapped: list = field(default_factory=list, repr=False)
    typed: list = field(default_factory=list, repr=False)
    # (recipient, text) for each owner-worded send that ran.
    sent: list = field(default_factory=list, repr=False)
    # Reports of quiet phone tasks that stopped early, shown once in the final reply.
    reports: list = field(default_factory=list, repr=False)

    def __post_init__(self):
        self.message = self.message if isinstance(self.message, str) else ""

    def contains(self, text):
        """True when text appears verbatim (case-insensitive, whitespace-normalised) in the message."""
        wanted = normalise(text) if isinstance(text, str) else ""
        if not wanted:
            return False
        return re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", normalise(self.message)) is not None


def begin(message):
    return owner_turn.set(OwnerTurn(message))


def current():
    return owner_turn.get()
