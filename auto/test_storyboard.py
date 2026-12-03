import json
import tempfile
import unittest
from contextlib import nullcontext
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch

from .editor import VOICE_ALIASES, caption_chunks, pronunciation, select_font, subtitles
from .editor_focus import NoTopicHere
from .local_vision import ModelTransportError, read_chat_stream
from .storyboard import (
    guide_directions,
    match_register,
    select_scenes,
    source_scope,
    statements,
    translated_control,
)


class StoryboardTests(unittest.TestCase):
    def test_stream_requires_final_marker_and_assembles_split_json(self):
        parts = [
            json.dumps({"message": {"content": piece}, "done": done}).encode()
            for piece, done in [('{"id":', False), ("1}", True)]
        ]
        self.assertEqual(read_chat_stream(parts, lambda elapsed: None), {"id": 1})
        with self.assertRaises(ModelTransportError):
            read_chat_stream(parts[:1], lambda elapsed: None)

    def test_temporary_model_failure_retries_only_once_and_names_stage(self):
        rows = [
            {"id": i, "start": i * 4, "end": i * 4 + 3, "text": "Open the door."}
            for i in range(3)
        ]
        notices = []
        with (
            patch("auto.storyboard.vision_server", return_value=nullcontext("test")),
            patch("auto.storyboard.time.sleep"),
            patch(
                "auto.storyboard.ask", side_effect=ModelTransportError("local")
            ) as ask_mock,
            self.assertRaisesRegex(RuntimeError, "Выбираю связные реплики"),
        ):
            select_scenes(rows, {}, "general", progress=notices.append)
        self.assertEqual(ask_mock.call_count, 2)
        self.assertIn("Повторяю запрос", notices[-1])

    def test_complete_sentences_have_distinct_times_and_promo_removed(self):
        rows = [
            {"start": 0, "end": 3, "text": "Head into the paper"},
            {"start": 3, "end": 7, "text": "mill. The door opens."},
            {
                "start": 7,
                "end": 11,
                "text": "Thanks for watching. For more guides check out our channel.",
            },
        ]
        actual = statements(rows, 11)
        self.assertEqual(
            [x["text"] for x in actual],
            ["Head into the paper mill.", "The door opens."],
        )
        self.assertEqual(actual[0]["end"], actual[1]["start"])

    def test_short_source_cannot_make_an_independent_story(self):
        with self.assertRaises(NoTopicHere):
            select_scenes(
                [{"id": 0, "text": "She called him.", "start": 0, "end": 5}],
                {},
                "secrets",
            )

    def test_legacy_voice_and_both_new_voices(self):
        self.assertEqual(VOICE_ALIASES["narrated"], "dub_male")
        self.assertEqual(VOICE_ALIASES["dub_female"], "dub_female")
        self.assertEqual(VOICE_ALIASES["original"], "original")

    def test_duplicate_ids_or_missing_russian_translation_regenerates(self):
        data = [
            {"id": i, "start": i * 5, "end": i * 5 + 4, "text": t}
            for i, t in enumerate(
                ["Go to the cave.", "Push the left wall.", "A door opens."]
            )
        ]
        result = [
            {"ids": [0, 1, 1], "title": "Дверь в пещере"},
            {"ids": [0, 1, 2], "title": "Дверь в пещере"},
            {
                "line_0": "Пойди к пещере.",
                "line_1": "Push",
                "line_2": "Появится дверь.",
            },
        ]
        with (
            patch("auto.storyboard.vision_server", return_value=nullcontext("test")),
            patch("auto.storyboard.ask", side_effect=result),
            self.assertRaises(NoTopicHere),
        ):
            select_scenes(data, {}, "general")

    def test_selected_rows_must_pass_independent_editor(self):
        data = [
            {"id": i, "start": i * 7, "end": i * 7 + 5, "text": t}
            for i, t in enumerate(
                ["Go to the dock.", "Find a key.", "It opens the hatch."]
            )
        ]
        selected = {"ids": [0, 1, 2], "title": "Ключ от люка"}
        translations = {
            "line_0": "Иди на причал.",
            "line_1": "Найди ключ.",
            "line_2": "Он открывает люк.",
        }
        review = {
            "coherent": False,
            "translation": True,
            "no_promo": True,
            "reason": "Нет ориентиров.",
        }
        with (
            patch("auto.storyboard.vision_server", return_value=nullcontext("test")),
            patch(
                "auto.storyboard.ask", side_effect=[selected, translations, review] * 2
            ),
            self.assertRaisesRegex(NoTopicHere, "Нет ориентиров"),
        ):
            select_scenes(data, {}, "general")

    def test_ordinary_moment_with_clickbait_title_is_rejected(self):
        rows = [
            {"id": i, "start": i * 6, "end": i * 6 + 5, "text": txt}
            for i, txt in enumerate(
                ["There is a wall.", "Stand near the wall.", "Now run home."]
            )
        ]
        plan = {"ids": [0, 1, 2], "title": "Скрытая комната"}
        with (
            patch("auto.storyboard.vision_server", return_value=nullcontext("test")),
            patch("auto.storyboard.ask", side_effect=[plan, plan]),
            self.assertRaisesRegex(NoTopicHere, "нет подтверждения"),
        ):
            select_scenes(rows, {"title": "Secret in GTA 6"}, "secrets")

    def test_archive_ignores_unrelated_opening_and_keeps_the_referent(self):
        rows = [
            {"id": 0, "start": 3, "end": 6, "text": "These pigeons are spies."},
            {
                "id": 1,
                "start": 18,
                "end": 21,
                "text": "The black fighter jets are on the right.",
            },
            {"id": 2, "start": 31, "end": 33, "text": "These are the fighter jets."},
            {
                "id": 3,
                "start": 47,
                "end": 48,
                "text": "You see this black fighter jet?",
            },
            {
                "id": 4,
                "start": 48.5,
                "end": 50,
                "text": "This is the one that I needed.",
            },
        ]
        source = {
            "source_start": 100,
            "source_ranges": [
                {"start": 118, "end": 133, "text": "secret black fighter jets"}
            ],
        }
        scoped, anchors = source_scope(rows, source)
        self.assertEqual([r["id"] for r in scoped], [1, 2, 3, 4])
        self.assertTrue(anchors)
        self.assertEqual(
            match_register(
                "These jets are on this right side.", "Истребители на этой стороне."
            ),
            "Истребители справа.",
        )
        self.assertEqual(
            match_register("The dock is on the left side.", "Это яхта."), ""
        )
        self.assertEqual(
            match_register("The blacked out ones.", "Тёмные машины."),
            "Те, что выкрашены в чёрный.",
        )
        self.assertEqual(
            match_register(rows[-1]["text"], "Это та машина, которую я искал."),
            "Вот то, что мне было нужно.",
        )

    def test_thematic_crop_skips_other_actions_without_an_identifiable_subject(self):
        rows = [
            {"id": 0, "start": 0, "end": 3, "text": "They got real military sims."},
            {"id": 1, "start": 16, "end": 18.4, "text": "It's the color of jet."},
            {
                "id": 2,
                "start": 18.4,
                "end": 22,
                "text": "The secret black fighter jets are on the right.",
            },
            {"id": 3, "start": 31, "end": 33, "text": "These are the fighter jets."},
            {"id": 4, "start": 34, "end": 36.5, "text": "The blacked out ones."},
            {"id": 5, "start": 36.5, "end": 38.5, "text": "Hold on a second."},
            {"id": 6, "start": 38.5, "end": 40, "text": "I got to pop one of these."},
        ]
        ranges = [
            {
                "start": 18,
                "end": 20,
                "role": "topic",
                "text": "they got secret black fighter jets",
            },
            {"start": 32, "end": 33, "role": "result", "text": "fighter jets"},
        ]
        scoped, _ = source_scope(rows, {"source_ranges": ranges})
        self.assertEqual(scoped[0]["id"], 2)
        self.assertNotIn(6, [s["id"] for s in scoped])

    def test_general_mode_cannot_claim_a_secret_from_the_archive_title(self):
        rows = [
            {"id": i, "start": i * 6, "end": i * 6 + 5, "text": t}
            for i, t in enumerate(
                ["There is a door.", "Open the door.", "The door opens."]
            )
        ]
        plan = {"ids": [0, 1, 2], "title": "Тайна двери"}
        with (
            patch("auto.storyboard.vision_server", return_value=nullcontext("test")),
            patch("auto.storyboard.ask", side_effect=[plan, plan]),
            self.assertRaisesRegex(NoTopicHere, "подтверждается в самой речи"),
        ):
            select_scenes(rows, {"title": "The greatest secret in GTA 6"}, "general")

    def test_game_controller_instruction_keeps_named_button(self):
        self.assertEqual(
            translated_control("Then hit square.", "Затем нажмём кнопку."),
            "Затем нажмём кнопку «Квадрат».",
        )
        self.assertEqual(translated_control("Press square.", "Проедьте дальше."), "")

    def test_greeting_does_not_mix_two_imperatives(self):
        fixed = match_register(
            "Let's pull up beside this person.", "Давайте подъедьте к этому человеку."
        )
        self.assertEqual(fixed, "Подъедьте к этому человеку.")
        self.assertEqual(
            match_register("Let's go.", "Давайте поедем."), "Давайте поедем."
        )

    def test_map_instruction_uses_only_supplied_anchors(self):
        source = "Head on over to Lummox County with your destination set for this location on the map at the ruins next to the river."
        self.assertEqual(
            guide_directions(source, "Установите цель."),
            "Отправляйтесь в округ Lummox. На карте отметьте руины у реки.",
        )
        self.assertEqual(
            guide_directions("There are ruins.", "Здесь руины."), "Здесь руины."
        )

    def test_register_and_car_verb(self):
        self.assertEqual(
            match_register(
                "And oh, it's actually pretty crazy.",
                "И, чёрт возьми, это реально безумно.",
            ),
            "Ничего себе.",
        )
        self.assertEqual(
            match_register("Hop in your car.", "Заезжайте в машину."),
            "Садитесь в машину.",
        )

    def test_captions_do_not_isolate_a_last_word(self):
        self.assertEqual(
            caption_chunks("Вы можете бить людей дверью во время езды."),
            ["Вы можете бить людей дверью во время езды."],
        )

    def test_captions_preserve_every_word(self):
        sentence = "У фабрики на берегу реки есть старый гараж, а за дверью видна потайная лестница."
        self.assertEqual(" ".join(caption_chunks(sentence)), sentence)

    def test_different_games_get_distinct_automatic_typography(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = select_font("auto", "all", {"title": "Minecraft stream"}, Path(tmp))
            b = select_font(
                "auto", "all", {"categories": ["League of Legends"]}, Path(tmp)
            )
            self.assertNotEqual(a[1], b[1])

    def test_remembered_game_font_respects_explicit_choice(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = {"title": "Grand Theft Auto VI live"}
            self.assertEqual(
                select_font("auto", "all", src, Path(tmp), {"гта 6": "sport"})[0],
                "sport",
            )
            self.assertEqual(
                select_font("neutral", "all", src, Path(tmp), {"гта 6": "sport"})[0],
                "neutral",
            )

    def test_caption_boundaries_are_adjacent_without_overlapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "captions.ass"
            s = "Около старой станции находится дверь. Ключ от неё лежит у лестницы, а за дверью спрятана карта."
            subtitles(
                p,
                "Заголовок",
                "Arial",
                "&H00FFFFFF",
                "@demo",
                "Twitch",
                {"ru": s},
                10,
                9,
                False,
            )
            rows = [
                line.split(",", 3)
                for line in p.read_text().splitlines()
                if ",Caption," in line
            ]
            self.assertGreater(len(rows), 1)
            for a, b in pairwise(rows):
                self.assertEqual(a[2], b[1])

    def test_pronunciation_is_separate_from_display_captions(self):
        self.assertIn(
            "изображением квадрата", pronunciation("В GTA 6 нажмите кнопку «Квадрат».")
        )
        self.assertIn("Джи ти эй шесть", pronunciation("GTA 6"))

    def test_auto_gta_and_explicit_neutral(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            style, font, *_ = select_font("auto", "all", {"title": "GTA VI"}, directory)
            self.assertEqual((style, font), ("gta", "Russo One"))
            self.assertTrue(any((directory / "fonts").iterdir()))
            self.assertEqual(select_font("neutral", "gta", {}, directory)[0], "neutral")
