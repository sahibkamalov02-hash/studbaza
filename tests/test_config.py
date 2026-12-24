import os

from studbaza import config


def test_env_quotes(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", {"C": "уже задано"})
    (tmp_path / ".env").write_text('# комментарий\nA=Карта 1, "Имя"\nB="в кавычках"\nC=новое\nD=\n', "utf-8")
    config.load_env(tmp_path / ".env")
    assert os.environ == {"A": 'Карта 1, "Имя"', "B": "в кавычках", "C": "уже задано", "D": ""}
