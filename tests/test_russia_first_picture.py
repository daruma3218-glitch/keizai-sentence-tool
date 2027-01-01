"""ロシア解体新書の最初の絵：図解スタジオの新しい設計（時代・場所・人物を先に決める）が、素材スタジオの回で最後まで通るか（2027-01-01）。

設計そのものの試験は zukai-tool/tests/test_roshia_first_picture.py。ここは、素材スタジオへの受け渡しだけを確かめる。
"""
import json
from types import SimpleNamespace

import pytest

import material_store as store
import russia_diagram as rd
import subscription_runtime
from test_materials import studio  # noqa: F401
from test_russia_diagram import SENTENCES, Ai, first_of, request_of, russia, saved  # noqa: F401
from zukai_port import picture, prompter

WHERE = "a railway camp near Lake Baikal, Siberia"


class FirstAi(Ai):
    """場面を決める段と、項目で返す設計の段にも答える AI の代わり。"""

    def __call__(self, system, query, **options):
        step = "場面" if "文ごとの場面を決めてください" in query else "絵の設計" if "場面の絵を設計してください" in query else ""
        if not step:
            return super().__call__(system, query, **options)
        self.asked.append(SimpleNamespace(step=step, system=system, query=query, **options))
        items = json.JSONDecoder().raw_decode(query, query.index("[\n"))[0]
        return json.dumps([(self.scene if step == "場面" else self.picture)(item) for item in items], ensure_ascii=False), {}

    def scene(self, item):
        return {"index": item["index"], "type": item["type"], "when": "1891, Russian Empire", "where": WHERE, "words": [item["excerpt"][:3]],
                "map_focus": "鉄道の始まりと終わり"}

    def picture(self, item):
        if item["type"] == "map":
            return {"index": item["index"], "designs": [{"type": "map", "map_spec": self.map}]}
        text = item["excerpt"]
        return {"index": item["index"], "designs": [{
            "type": item["type"], "picture": f"{item['type']} of scene {item['index']}: eight railway workers lay iron rails beside a pine "
                                             "forest while a steam locomotive waits behind them.",
            "words": [{"text": text[:3], "at": "on the left"}, {"text": text[3:6], "at": "on the right"}],
            "chart": {"form": "bar", "items": [{"name": "", "shown": "10年"}, {"name": "移民", "shown": "350万人"}]}}]}


@pytest.fixture
def first(russia, monkeypatch):  # noqa: F811
    monkeypatch.delenv("ZUKAI_ROSHIA_FIRST", raising=False)
    russia.ai = FirstAi()
    monkeypatch.setattr(subscription_runtime, "generate", russia.ai)
    return russia


def test_scenes_reach_every_first_picture_in_16_9(first):
    d = first.make()
    assert all((d / "images" / f"{no}.png").is_file() for no in range(1, 6)) and saved(d)
    assert first.ai.steps() == ["分析", "要所", "場面", "絵の設計"]  # 足した AI は、場面を決める1回だけ
    assert all(e["scene"]["where"] == WHERE for e in store.read(d / rd.POINTS)["excerpts"])
    # 画像は前と同じ4枚。「10年で350万人」は長さを比べる数字が1つなので、グラフではなくイメージ画像になる
    assert first.pictures.scenes() == [("1", "diagram"), ("2", "illustration"), ("3", "realphoto"), ("4", "illustration")]
    for call in first.pictures.calls:
        assert call.size == picture.PHOTO_SIZE and call.prompt.startswith(prompter.BRIEF_MARK)
        assert WHERE in call.prompt and "no Kremlin" in call.prompt


def test_a_remake_keeps_the_time_and_the_place(first):
    d = first.make()
    first.adopt(d)
    first.ai.asked, first.pictures.calls = [], []
    result = first.variant(d, "retype-1", kind="generate", no=1, count=1, candidate_id=first_of(d, 1)["id"],
                           target_type="illustration", instruction="人物を大きく")
    assert result.status_code == 200, result.text
    (design,), (call,) = first.ai.asked, first.pictures.calls
    assert design.step == "絵の設計" and WHERE in design.query and "人物を大きく" in design.query
    assert call.size == picture.PHOTO_SIZE and WHERE in call.prompt and request_of(d, "retype-1")[0]["status"] == "completed"


def test_a_scene_step_that_fails_still_makes_the_pictures(first):
    first.ai.scene = lambda item: {"index": 0}
    d = first.make()
    assert all((d / "images" / f"{no}.png").is_file() for no in range(1, 6)) and saved(d)
    assert not any("scene" in e for e in store.read(d / rd.POINTS)["excerpts"])
