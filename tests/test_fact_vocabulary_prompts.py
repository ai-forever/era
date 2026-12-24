"""Keep both encoding prompts consistent with the accepted grammar."""

from era.core.fact_vocabulary import FACT_VOCABULARY_PROMPT, _UNSAFE, directed_fact


def test_vocabulary_matches_parser():
    example = "shipment to delivered cargo weight kg"
    assert example in FACT_VOCABULARY_PROMPT
    assert directed_fact("identify delivered cargo weight kg", example)
    for word in sorted(_UNSAFE):
        assert word in FACT_VOCABULARY_PROMPT.rsplit(": ", 1)[-1].rstrip(".\n").split(", ")
        assert not directed_fact(f"identify cargo {word} weight", f"shipment to cargo {word} weight")
    assert not directed_fact("identify cargo weight", "shipment to cargo volume")
    assert not directed_fact("identify cargo weight kg", "shipment to cargo weight lb")
