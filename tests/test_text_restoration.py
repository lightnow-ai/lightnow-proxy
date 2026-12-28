"""Restoration of literal braces is limited to complete verified user echoes."""

import pytest

from lightnow_gateway.text_restoration import Restorer

ALIAS = "[P2_" + "a" * 32 + "]"
ADDRESS = "alice@example.org"
ECHO = "Send to {" + ALIAS + "}."
ORIGINAL = "Send to {" + ADDRESS + "}."


def test_verified_echo_preserves_delimiters_and_counts_their_bytes():
    limit = len(ORIGINAL.encode())
    restore = Restorer({ALIAS: ADDRESS}, limit)
    assert restore(ECHO, final=True, verified_echo=True) == ORIGINAL
    assert restore.matches(ECHO)
    with pytest.raises(ValueError, match="Oversized expansion"):
        Restorer({ALIAS: ADDRESS}, limit - 1)(ECHO, final=True, verified_echo=True)


@pytest.mark.parametrize(("final", "verified"), [(True, False), (False, True)])
def test_braced_alias_requires_verified_complete_echo(final, verified):
    with pytest.raises(ValueError, match="Unsafe response"):
        Restorer({ALIAS: ADDRESS}, 256)(ECHO, final=final, verified_echo=verified)


@pytest.mark.parametrize("text", [
    "{{TOKEN}}", "${TOKEN}", "mailto:{TOKEN}", "https://example.org/{TOKEN}",
    "[link]({TOKEN})", "`{TOKEN}`", '{"email": "{TOKEN}"}', "{TOKEN} and {other}",
])
def test_verified_echo_rejects_active_contexts(text):
    with pytest.raises(ValueError, match="Unsafe response"):
        Restorer({ALIAS: ADDRESS}, 256)(text.replace("TOKEN", ALIAS), final=True, verified_echo=True)


def test_verified_echo_still_requires_a_known_alias():
    with pytest.raises(ValueError, match="Unknown placeholder"):
        Restorer({}, 256)(ECHO, final=True, verified_echo=True)
