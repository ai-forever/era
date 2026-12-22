"""A concurrent publication cannot replace a previous writer."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from era.foundation.runtime_io import publish_new_file


def test_publish_exactly_once(tmp_path):
    target = tmp_path / "current"
    inputs = [tmp_path / str(i) for i in range(12)]
    for p in inputs:
        p.write_bytes(p.name.encode() * 1024)

    def publish(p):
        try:
            publish_new_file(p, target)
            return p
        except FileExistsError:
            return None

    with ThreadPoolExecutor(6) as pool:
        winners = [v for v in pool.map(publish, inputs) if v is not None]
    (winner,) = winners
    assert target.read_bytes() == winner.name.encode() * 1024
    for p in inputs:
        if p != winner:
            assert p.read_bytes() == p.name.encode() * 1024
            with pytest.raises(FileExistsError):
                publish_new_file(p, target)
    assert target.read_bytes() == winner.name.encode() * 1024
