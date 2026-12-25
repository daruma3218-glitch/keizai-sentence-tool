"""AI の実写風の右上の「イメージ」の印（photo_mark.py・2026-12-25）。

どのチャンネルでも、どの作り方・直し方でも、正しい向きで1つだけ入る。偽物にするのは画像AIの通信だけで、ほかは本物の道を通す。
"""
import base64
from io import BytesIO
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from PIL import Image, ImageChops, ImageOps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
import generator
import image_files
import material_photo
import material_store as store
import photo_mark
import variant_review
from test_materials import make_job, studio  # noqa: F401
from test_russia_diagram import russia  # noqa: F401  図解スタジオと同じ作り方の回

SIZE = (1536, 864)
CORNER = [[[750, 0], [1000, 0], [1000, 250], [750, 250]]]  # 印のある右上を囲む（1000分の1の目盛り）
PROVIDERS = ["gpt-image", "nanobanana"]


def scene(size=SIZE):
    """明るさの変わる絵。左右で違うので、反転したかどうかも分かる。"""
    ramp = Image.linear_gradient("L").resize(size)
    side = Image.linear_gradient("L").rotate(90).resize(size)
    return Image.merge("RGB", (ramp, side, ImageChops.invert(ramp)))


def touched(image):
    """画像AIが直した絵。左下の角だけが変わる。"""
    done = image.copy()
    done.paste("white", (0, image.height - 60, 60, image.height))
    return done


def cornered(image):
    """囲んだ右上（CORNER）だけが緑になった絵。"""
    done = image.copy()
    done.paste("green", (1151, 0, 1536, 217))
    return done


def png(image):
    with BytesIO() as buffer:
        image.save(buffer, "PNG")
        return buffer.getvalue()


def read(source):
    with Image.open(source) as image:
        return image.convert("RGB")


def off(one, other):
    """2枚の絵の、いちばん大きな色の差。"""
    return max(high for _, high in ImageChops.difference(one, other).getextrema())


def marked_once(image, plain):
    """正しい向きの印が1つだけ入り、外すと plain に戻る（二重の印・裏返しの印が残っていれば、差が大きくなる）。"""
    with photo_mark.unmarked(image) as bare:
        return photo_mark.present(image) and off(bare, plain) <= 8


@pytest.fixture
def painter(monkeypatch):
    """画像AIの代わり。見せられた絵を seen に残し、1枚目（見せられていなければ scene）に change を加えて返す。"""
    studio_ai = SimpleNamespace(seen=[], change=touched)

    def paint(given):
        pictures = [read(BytesIO(data)) for data in given]
        studio_ai.seen += pictures
        return png(studio_ai.change(pictures[0] if pictures else scene()))

    def openai(images, method, consume, image=(), **options):
        given = [each.read() for each in (image if isinstance(image, list) else [image])] if method == "edit" else []
        return consume(SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(paint(given)).decode(), url=None)]))

    def gemini(client, consume, contents=(), **options):
        given = [part.inline_data.data for part in contents if getattr(part, "inline_data", None)] if isinstance(contents, list) else []
        blob = SimpleNamespace(mime_type="image/png", data=paint(given))
        return consume(SimpleNamespace(parts=[SimpleNamespace(inline_data=blob)]))

    monkeypatch.setattr(generator, "consume_openai_image", openai)
    monkeypatch.setattr(generator, "consume_gemini_image", gemini)
    return studio_ai


@pytest.fixture
def bench(studio, painter, monkeypatch):  # noqa: F811
    """1つの場面に候補を置き、素材選びの画面と同じ頼み方で直す道具。"""
    client, headers, root = studio
    d, _, _ = make_job(root)
    monkeypatch.setattr(app, "resolve_channel_keys", lambda config: {"openai": "test", "gemini": "test"})

    def use(provider, **settings):
        context = store.read(d / "material_context.json")
        context["profile"].update(provider=provider, type_providers={}, **settings)
        store.save(d / "material_context.json", context)

    def put(image, route="realphoto", no=1):
        image.save(root / "put.png")
        with store.LOCK:
            library = store.load_library(d)
            made = store.snapshot(d, library, no, root / "put.png", "候補", {"route": route})
            store.commit_library(d, library, "fixture")
        return made

    def ask(kind, source=None, **body):
        library = store.load_library(d)
        answer = client.post(f"/api/material-jobs/{d.name}/variant", headers=headers, data={
            "request_id": f"photo-mark-{len(library['requests']):03}", "no": "1", "kind": kind,
            "revision": str(library["revision"]), **({"candidate_id": source["id"]} if source else {}), **body})
        assert answer.status_code == 200, answer.text
        made = answer.get_json()["library"]["candidates"]["1"][-1]
        assert made not in library["candidates"]["1"]
        return made, read(d / made["filename"])

    return SimpleNamespace(use=use, put=put, ask=ask, ai=painter, dir=d)


# ---- 部品 ----

def test_the_same_part_is_used_in_both_studios():
    assert photo_mark.FONT.is_file()
    twin = ROOT.parent / "zukai-tool"
    if not (twin / "photo_mark.py").exists():
        pytest.skip("図解スタジオが隣に無い")
    lines = lambda path: path.read_text(encoding="utf-8").splitlines()  # 改行の形の違いは数えない
    assert lines(twin / "photo_mark.py") == lines(ROOT / "photo_mark.py")
    assert (twin / "assets/fonts" / photo_mark.FONT.name).read_bytes() == photo_mark.FONT.read_bytes()


@pytest.mark.parametrize("size", [(1536, 864), (1820, 1024), (2048, 1152), (640, 360)])
def test_the_mark_goes_on_once_and_comes_off(size):
    plain = scene(size)
    marked = photo_mark.stamp(plain)
    assert marked_once(marked, plain) and not photo_mark.present(plain)
    assert off(photo_mark.stamp(marked), marked) == 0  # 2回押しても重ならない
    assert not photo_mark.present(ImageOps.mirror(marked))
    left, top, right, bottom = photo_mark.place(size)
    assert left > size[0] * 0.8 and bottom < size[1] * 0.2 and right < size[0]  # 右上


# ---- 作る ----

@pytest.mark.parametrize("provider", PROVIDERS)
def test_every_channel_marks_its_photos_and_nothing_else(painter, tmp_path, provider):
    channels = json.loads((ROOT / "channels.json").read_text(encoding="utf-8"))["channels"]
    kinds = ("realphoto", "diagram", "illustration", "chart", "map")  # 最後の2つは、データで描けずに AI が代わりに描いた絵
    for channel in channels:
        settings = channel["defaults"]
        done = generator.run_parallel_generation(
            [{"index": n, "prompt": "a harbour", "type": kind} for n, kind in enumerate(kinds, 1)],
            tmp_path / channel["id"], provider=provider, openai_api_key="test", gemini_api_key="test", concurrency=1,
            style_preset=settings.get("style_preset", "flat_infographic"), channel_id=channel["id"])
        assert all(each["success"] for each in done), done
        for each in done:
            image = read(tmp_path / channel["id"] / each["filename"])
            assert photo_mark.present(image) is (each["type"] == "realphoto"), (channel["id"], each["type"])


def test_no_setting_can_switch_the_mark_off():
    names = [path for path in [*ROOT.glob("*.py"), ROOT / "channels.json"] if "watermark" in path.read_text(encoding="utf-8")]
    assert not names


def test_a_photo_without_its_mark_is_never_kept(painter, tmp_path, monkeypatch):
    def broken(image):
        raise OSError("cannot open resource")
    monkeypatch.setattr(photo_mark, "stamp", broken)
    monkeypatch.setattr(generator.time, "sleep", lambda seconds: None)
    done = generator.run_parallel_generation([{"index": 1, "prompt": "a harbour", "type": "realphoto"}], tmp_path / "images",
                                             provider="gpt-image", openai_api_key="test")
    assert not done[0]["success"] and not list((tmp_path / "images").glob("*"))


def test_later_pictures_never_see_the_mark(painter, tmp_path):
    """同じ物が何度も出る回では、最初の絵を後の絵の見本にする。見本に印があると、字まで描き写される。"""
    done = generator.run_parallel_generation(
        [{"index": 1, "prompt": "a tanker", "type": "realphoto", "entity_role": "canonical", "entity_name": "タンカー"},
         {"index": 2, "prompt": "a tanker", "type": "illustration", "entity_role": "follower", "entity_ref_of": 1,
          "entity_name": "タンカー"}],
        tmp_path, provider="nanobanana", gemini_api_key="test")
    assert all(each["success"] for each in done) and len(painter.seen) == 1
    assert off(painter.seen[0], touched(scene())) <= 6
    assert marked_once(read(tmp_path / "1.png"), touched(scene())) and not photo_mark.present(read(tmp_path / "2.png"))


# ---- 直す ----

@pytest.mark.parametrize("provider", PROVIDERS)
def test_fixing_again_and_again_keeps_one_readable_mark(bench, provider):
    """手直し → 反転 → 囲んで修正 → 文字の打ち替え → 反転 を続けても、印は右上に1つ。画像AIには、印の無い絵だけを見せる。"""
    bench.use(provider)
    made, image = bench.ask("edit", bench.put(photo_mark.stamp(scene())), instruction="空を夕方に")
    assert marked_once(image, touched(scene()))
    made, image = bench.ask("flip", made)
    assert marked_once(image, ImageOps.mirror(touched(scene())))

    with photo_mark.unmarked(image) as bare:
        before = bare.copy()
    bench.ai.change = cornered
    made, image = bench.ask("edit", made, instruction="看板を消す", edit_scope="regions", regions=json.dumps(CORNER))
    assert marked_once(image, cornered(before))  # 囲んだ所は、印の下まで直っている
    assert off(image.crop((0, 0, 1151, 864)), before.crop((0, 0, 1151, 864))) == 0  # 囲みの外は変わらない

    typed = image.copy()  # 画面では、印の入った絵の上で文字を打ち替える
    typed.paste("yellow", (1100, 0, 1536, 200))
    made, image = bench.ask("text", made, image=(BytesIO(png(typed)), "text.png"), boxes=json.dumps([[1100, 0, 1536, 200]]),
                            summary=json.dumps([{"mode": "type", "text": "18万円", "scale": 1, "color": ""}]))
    assert photo_mark.present(image) and image.getpixel((1110, 190)) == (255, 255, 0)
    place = photo_mark.place(SIZE)
    assert off(image.crop(place), photo_mark.stamp(cornered(before)).crop(place)) <= 8  # 印の所は、打ち替えた絵で上書きしない

    with photo_mark.unmarked(image) as bare:
        want = ImageOps.mirror(bare)
    assert marked_once(bench.ask("flip", made)[1], want)
    assert len(bench.ai.seen) >= 2 and not any(map(photo_mark.present, bench.ai.seen))


@pytest.mark.parametrize("route", ["realphoto", "diagram"])
@pytest.mark.parametrize("kind,fixed,body", [
    ("edit", touched, {"instruction": "空を夕方に"}), ("flip", ImageOps.mirror, {}),
    ("edit", cornered, {"instruction": "看板を消す", "edit_scope": "regions", "regions": json.dumps(CORNER)}),
    ("text", touched, {"boxes": "[[0, 800, 90, 864]]", "summary": '[{"mode": "type", "text": "駅"}]'})])
def test_older_photos_get_the_mark_when_fixed_and_diagrams_do_not(bench, kind, fixed, body, route):
    bench.ai.change, wanted = fixed, fixed(scene())
    drawn = {"image": (BytesIO(png(wanted)), "text.png")} if kind == "text" else {}
    _, image = bench.ask(kind, bench.put(scene(), route), **body, **drawn)
    assert marked_once(image, wanted) if route == "realphoto" else off(image, wanted) <= 1


def test_remaking_as_another_type_follows_the_new_type(bench):
    photo = bench.put(photo_mark.stamp(scene()))
    made, image = bench.ask("generate", photo, target_type="illustration")
    assert made["route"] == "illustration" and not photo_mark.present(image)
    bench.ai.change = ImageOps.mirror
    made, image = bench.ask("generate", made, target_type="realphoto")
    assert made["route"] == "realphoto" and photo_mark.present(image)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_combining_with_a_photo_marks_the_result(bench, provider):
    """AI の実写風を足した絵は、本物の写真に見えうる。2枚とも、印は外して見せる。"""
    bench.use(provider)
    large = scene((2752, 1536))
    photo = bench.put(photo_mark.stamp(large), no=3)
    base = bench.put(ImageOps.mirror(scene()), "diagram")
    made, image = bench.ask("edit", base, instruction="2枚目の人物を右下に", combine_no="3", combine_id=photo["id"])
    assert marked_once(image, touched(ImageOps.mirror(scene()))) and made["photo_edit"]
    first, second = bench.ai.seen
    assert second.size == (2048, 1143) and not photo_mark.present(first) and not photo_mark.present(second)
    assert off(second, large.resize(second.size, Image.Resampling.LANCZOS)) <= 8

    bench.ai.change = ImageOps.flip
    _, image = bench.ask("edit", made, instruction="上下を逆に")  # 種類は図解のままでも、もう一度直した絵に印が残る
    assert marked_once(image, ImageOps.flip(touched(ImageOps.mirror(scene()))))
    bench.ai.change = touched
    drawing = bench.put(ImageOps.flip(scene()), "illustration", no=3)
    _, image = bench.ask("edit", base, instruction="2枚目を左に", combine_no="3", combine_id=drawing["id"])
    assert off(image, touched(ImageOps.mirror(scene()))) <= 1  # 絵どうしの組み合わせには入れない


def test_shrinking_a_large_photo_keeps_a_mark_that_can_come_off(tmp_path):
    photo_mark.stamp(scene((2752, 1536))).save(tmp_path / "large.png")
    small = read(material_photo.edit_copy(tmp_path / "large.png", tmp_path, "first"))
    assert max(small.size) == material_photo.EDIT_SIDE
    assert marked_once(small, scene((2752, 1536)).resize(small.size, Image.Resampling.LANCZOS))


def test_a_sideways_phone_photo_is_mirrored_as_it_looks(tmp_path):
    with Image.new("RGB", (120, 80), "white") as photo:
        photo.paste("red", (0, 0, 30, 80))  # 記録では左、見える向きでは上
        exif = photo.getexif()
        exif[274] = 6
        photo.save(tmp_path / "phone.jpg", exif=exif, quality=95)
    material_photo.mirror(tmp_path / "phone.jpg", tmp_path / "out.png")
    out = read(tmp_path / "out.png")
    assert out.size == (80, 120) and out.getpixel((40, 5))[1] < 60 < 200 < out.getpixel((40, 110))[1]


def test_pictures_without_the_mark_are_sent_as_they_are(tmp_path):
    for name, image in (("plain.png", scene()), ("small.png", scene((96, 54)))):
        image.save(tmp_path / name)
        assert image_files.without_mark(tmp_path / name) == ((tmp_path / name).read_bytes(), False)
    (tmp_path / "broken.png").write_bytes(b"not a picture")
    assert image_files.without_mark(tmp_path / "broken.png") == (b"not a picture", False)


def test_the_reviewer_is_told_what_the_mark_is():
    assert f"「{photo_mark.TEXT}」" in variant_review._COMMON_RULES


# ---- ロシア解体新書（図解スタジオと同じ作り方の回）----

def test_russia_marks_photos_in_the_zukai_way_of_drawing(russia):  # noqa: F811
    d = russia.make()
    kinds = {row["no"]: row["type"] for row in store.read(d / "manifest.json")["rows"]}
    shown = {no: photo_mark.present(read(d / "images" / f"{no}.png")) for no in kinds}
    assert shown == {no: kind == "realphoto" for no, kind in kinds.items()} and any(shown.values())

    no = next(n for n, kind in kinds.items() if kind == "realphoto")
    assert russia.post(d, "sync").status_code == 200
    russia.pictures.calls.clear()
    for turn, body in enumerate(({"kind": "edit", "instruction": "空を夕方に"}, {"kind": "flip"},
                                 {"kind": "generate", "target_type": "diagram"})):
        source = store.load_library(d)["candidates"][str(no)][-1]
        answer = russia.variant(d, f"photo-mark-{turn:03}", no=str(no), candidate_id=source["id"], **body)
        assert answer.status_code == 200, answer.text
        made = answer.get_json()["library"]["candidates"][str(no)][-1]
        image = read(d / made["filename"])
        assert photo_mark.present(image) is (made["route"] == "realphoto") is (body["kind"] != "generate")
        assert not photo_mark.present(ImageOps.mirror(image))
    sent = next(call for call in russia.pictures.calls if call.method == "edit").image[1]
    frame = read(BytesIO(sent)).crop((0, 80, 1536, 944))  # 1536x1024 の中の、元の絵の範囲
    assert not photo_mark.present(frame) and off(frame, Image.new("RGB", SIZE, frame.getpixel((0, 400)))) <= 6
