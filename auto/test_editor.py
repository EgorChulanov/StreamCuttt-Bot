import unittest

from .editor import filter_scene_claims, spoken_captions
from .editor_focus import NoTopicHere, focus_marker, theme_bounds, theme_copy
from .local_vision import is_russian


class SceneEvidenceTest(unittest.TestCase):
    def test_visible_text_is_not_a_transcript(self):
        hud = {"kind": "screen_text", "text": "New location unlocked"}
        speech = {"kind": "speech", "text": "I found the door"}
        self.assertEqual(spoken_captions({"transcript": [hud]}), [])
        self.assertEqual(spoken_captions({"transcript": [hud, speech]}), [speech])
        self.assertEqual(spoken_captions({"transcript_segments": [speech]}), [speech])

    def test_narration_language(self):
        self.assertFalse(is_russian("JKS wins 1v4"))
        self.assertTrue(is_russian("JKS остался один против четверых."))

    def test_unsubstantiated_gta_easter_egg_is_suppressed(self):
        scene = {
            "start": 4,
            "end": 30,
            "title": "Секрет GTA VI",
            "hook": "Здесь спрятана пасхалка.",
            "basis": "модель",
        }
        checked = filter_scene_claims(scene, "Old racing game", [{"text": "turn left"}])
        self.assertEqual(checked["hook"], "")
        self.assertEqual((checked["start"], checked["end"]), (4, 30))

    def test_source_and_transcript_may_support_a_topic(self):
        scene = {
            "title": "Пасхалка в GTA 6",
            "hook": "На стене видна надпись.",
            "basis": "",
        }
        self.assertEqual(
            filter_scene_claims(scene, "GTA VI", [{"text": "I found an easter egg"}]),
            scene,
        )


class ThematicCutTest(unittest.TestCase):
    def test_source_title_alone_cannot_validate_a_clip(self):
        source = {"title": "GTA 6 Government Spy Terminator Secret Boss Fight"}
        self.assertIsNone(
            focus_marker(source, [{"text": "Here is a car", "start": 0, "end": 2}], 45)
        )
        with self.assertRaises(NoTopicHere):
            focus_marker({"title": "GTA VI"}, [], 45)

    def test_selects_timed_evidence_and_keeps_author_claim_attributed(self):
        source = {"title": "GTA VI easter egg?"}
        marker = focus_marker(
            source,
            [{"text": "My theory is that it's a secret", "start": 76, "end": 79}],
            90,
        )
        start, end = theme_bounds(marker, 90, 2, 27)
        self.assertLess(start, 76)
        self.assertGreater(end, 79)
        title, narration, _ = theme_copy(
            source, marker, "Это официальная пасхалка GTA VI."
        )
        self.assertEqual(title, "Версия автора о GTA VI")
        self.assertIn("его версия", narration)
        self.assertNotIn("официаль", narration)

    def test_theme_preserves_the_objects_actually_mentioned_by_the_creator(self):
        source = {"title": "Cursed Knife, Lighthouse and Ghost Ship Easter Egg"}
        marker = {
            "kind": "speech",
            "excerpt": "knife from the haunted lighthouse and ghost ship",
        }
        _, text, _ = theme_copy(
            source, marker, "", "Новая вещь заменит скучную старую."
        )
        self.assertIn("нож, маяк и призрачный корабль", text)
        self.assertIn("Автор", text)
        self.assertNotIn("скучн", text)

    def test_distinguishable_headlines_on_two_real_snippets(self):
        hats = {
            "kind": "speech",
            "excerpt": "each other's names, just like Mario and Luigi's iconic hats.",
        }
        objects = {
            "kind": "speech",
            "excerpt": "a cool item, like the cursed knife from the haunted lighthouse and ghost ship.",
        }
        a = theme_copy({"title": "Mario and Luigi Hat Easter Egg"}, hats, "")
        b = theme_copy(
            {"title": "Cursed Knife, Ghost Ship Lighthouse Easter Egg"}, objects, ""
        )
        self.assertEqual(a[0], "Кепки как у Марио и Луиджи")
        self.assertEqual(b[0], "Нож, маяк и призрачный корабль")

    def test_chapter_marker_must_fall_inside_download(self):
        source = {
            "title": "Easter eggs",
            "source_start": 120,
            "topic_evidence": {
                "field": "chapter",
                "excerpt": "New secret",
                "start_time": 135,
            },
        }
        self.assertEqual(focus_marker(source, [], 30)["at"], 15)
        source["source_start"] = 150
        self.assertIsNone(focus_marker(source, [], 30))


if __name__ == "__main__":
    unittest.main()
