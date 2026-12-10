import pytest

import coco
from coco.__main__ import main


def test_import() -> None:
    assert coco.__version__


def test_version_flag(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == "coco 0.1.1"
