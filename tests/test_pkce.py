"""PKCE verifier and S256 challenge."""

from coco.pkce import challenge, new_state, new_verifier


def test_rfc7636_appendix_b_and_fresh_secrets() -> None:
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    assert len(new_verifier()) >= 43
    assert new_state() != new_state()
