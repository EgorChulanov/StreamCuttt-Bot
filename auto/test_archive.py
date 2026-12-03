import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import archive, discovery, editor


class ArchiveTests(unittest.TestCase):
    def test_default_only_fetches_verified_broadcasts_from_the_selected_channel(self):
        replay = "https://www.youtube.com/watch?v=ABCDEFGHIJK"
        upload = "https://www.youtube.com/watch?v=BBCDEFGHIJK"
        rows = [
            {
                "url": replay,
                "title": "Gameplay",
                "live_status": "was_live",
                "duration": 3600,
            },
            {
                "url": upload,
                "title": "Uploaded guide",
                "live_status": "not_live",
                "duration": 3600,
            },
        ]
        with patch.object(discovery, "_list_page", return_value=rows) as pages:
            result = discovery.discover(
                [{"platform": "youtube", "handle": "Source"}], focus="secrets"
            )
        self.assertEqual([r["source_url"] for r in result], [replay])
        self.assertEqual(pages.call_count, 1)
        self.assertEqual(
            pages.call_args.args[0], "https://www.youtube.com/@Source/streams"
        )

    def test_mixed_search_is_the_only_archive_mode_with_an_upload_fallback(self):
        row = {
            "source_url": "u",
            "kind": "video",
            "channel": "Source",
            "platform": "youtube",
        }
        with (
            patch.object(discovery, "discover", return_value=[row]),
            patch.object(
                discovery, "fetch", return_value={"source_kind": "video"}
            ) as fetch,
        ):
            with self.assertRaises(discovery.DiscoveryError):
                discovery.discover_and_fetch([], ".")
            fetch.assert_not_called()
            self.assertEqual(
                discovery.discover_and_fetch([], ".", source_mode="mixed"),
                {"source_kind": "video"},
            )

    def test_selected_archive_window_comes_from_late_in_the_full_track(self):
        rows = [
            {"start": 0, "end": 2, "text": "Welcome to the game."},
            {
                "start": 10900,
                "end": 10904,
                "text": "Behind this lighthouse, the entrance is below a bridge.",
            },
            {"start": 10907, "end": 10911, "text": "Here is the hidden room."},
            {"start": 10914, "end": 10918, "text": "Enter the door behind it."},
            {
                "start": 10921,
                "end": 10925,
                "text": "The secret room opened. We found the key.",
            },
        ]
        result = archive.choose_passage(
            {"scan": {"duration": 15000}, "cues": rows}, "secrets"
        )
        self.assertGreater(result["start"], 10800)
        self.assertEqual(
            {x["role"] for x in result["ranges"]},
            {"location", "action", "topic", "result"},
        )
        self.assertTrue(
            all(
                0 <= c["start"] < c["end"] <= result["length"] + 0.001
                for c in result["transcript"]
            )
        )

    def test_bunker_and_generic_hype_do_not_prove_an_easter_egg(self):
        for words in (
            "There is a bunker.",
            "Maybe here is a hidden room!",
            "Subscribe for Easter eggs.",
        ):
            rows = [
                {"start": i * 5, "end": i * 5 + 3, "text": s}
                for i, s in enumerate(
                    [
                        "Here is the entrance.",
                        words,
                        "Enter the door.",
                        "The bunker opened.",
                    ]
                )
            ]
            with self.assertRaises(discovery.DiscoveryError):
                archive.choose_passage(
                    {"scan": {"duration": 60}, "cues": rows}, "secrets"
                )

    def test_partial_track_uses_full_audio_path_and_caches_success(self):
        item = {
            "id": "test",
            "duration": 400,
            "formats": [{"acodec": "opus"}],
            "automatic_captions": {
                "en-orig": [{"ext": "json3", "url": "https://youtube.com/fake"}]
            },
        }
        body = json.dumps(
            {
                "events": [
                    {"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "start"}]}
                ]
            }
        ).encode()
        with (
            TemporaryDirectory() as folder,
            patch.object(archive, "CACHE", Path(folder)),
            patch.object(archive, "_request", return_value=body),
            patch.object(
                archive,
                "_audio_index",
                return_value={
                    "scan": {"complete": True},
                    "cues": [{"text": "available"}],
                },
            ) as asr,
        ):
            self.assertIsNone(archive.index_archive(item, allow_media=False))
            asr.assert_not_called()
            self.assertEqual(archive.index_archive(item), archive.index_archive(item))
            self.assertEqual(asr.call_count, 1)

    def test_no_audio_runs_visual_reader_with_an_explicit_stride(self):
        item = {"id": "silent", "duration": 400, "formats": [{"acodec": "none"}]}
        fake = {
            "scan": {"method": "full_video_ocr_samples", "sample_interval_seconds": 10},
            "cues": [],
        }
        with (
            TemporaryDirectory() as folder,
            patch.object(archive, "CACHE", Path(folder)),
            patch.object(archive, "_screen_index", return_value=fake) as ocr,
            patch.object(archive, "_audio_index") as asr,
        ):
            self.assertEqual(archive.index_archive(item), fake)
            ocr.assert_called_once()
            asr.assert_not_called()

    def test_verified_catalog_distinguishes_livestreams_from_timeless_uploads(self):
        catalog = archive.load_catalog()
        self.assertGreaterEqual(len(catalog), 12)
        for row in catalog:
            self.assertTrue(
                row["archiveUrl"].startswith(
                    (
                        "https://www.twitch.tv/videos/",
                        "https://www.youtube.com/watch?v=",
                    )
                )
            )
            self.assertTrue(row["checkedAt"])
            self.assertEqual(row["game"], "gta")
        self.assertTrue(
            any(c.get("explicitSecret") for c in catalog if c["platform"] == "twitch")
        )

    def test_recent_verified_window_returns_before_network_and_keeps_avatar(self):
        row = {
            "channel": "Creator",
            "source_url": "https://www.youtube.com/watch?v=ABCDEFGHIJK",
            "platform": "youtube",
            "kind": "replay",
            "duration": 13019,
            "title": "GTA",
            "focus": "secrets",
        }
        with (
            TemporaryDirectory() as root,
            patch.object(discovery, "_media_root", return_value=Path(root)),
        ):
            cache = discovery._window_cache(row["source_url"], 70, 60)
            cache.mkdir()
            name = "source-0000000000000001.mp4"
            (cache / name).write_bytes(b"ftyp+check")
            avatar = Path(root) / "avatar.png"
            avatar.write_bytes(b"asset")
            (cache / "receipt.json").write_text(
                json.dumps({"name": name, "bytes": 10, "duration": 60, "metadata": {}})
            )
            item = {
                **row,
                "source_kind": "archive",
                "source_start": 70,
                "duration": 60,
                "avatar_path": str(avatar),
                "path": "original",
            }
            discovery._remember_archive(item, 60, "secrets")
            with (
                patch.object(archive, "cached_passage_status", return_value=1),
                patch.object(
                    discovery, "_resolve", side_effect=AssertionError("Redownload")
                ),
            ):
                kept = discovery._fetch_archive(
                    [row], Path(root) / "work", "secrets", None
                )
            self.assertTrue(kept["media_from_cache"])
            self.assertEqual(Path(kept["path"]).read_bytes(), b"ftyp+check")
            self.assertEqual(Path(kept["avatar_path"]).read_bytes(), b"asset")
            self.assertIsNone(discovery._reuse_verified(
                {**row, "_exclude_windows": [[119.0, 125.0]]}, Path(root) / "again", "secrets"
            ))
            self.assertIsNotNone(discovery._reuse_verified(
                {**row, "_exclude_windows": [[130.0, 148.0]]}, Path(root) / "again", "secrets"
            ))

    def test_temporary_playback_failure_does_not_launch_an_unrelated_full_asr(self):
        youtube = {
            "channel": "Creator",
            "source_url": "https://www.youtube.com/watch?v=ABCDEFGHIJK",
            "platform": "youtube",
            "kind": "replay",
            "duration": 13019,
            "title": "GTA",
        }
        twitch = {
            **youtube,
            "platform": "twitch",
            "source_url": "https://www.twitch.tv/videos/123",
        }
        with (
            patch.object(archive, "cached_passage_status", return_value=1),
            patch.object(discovery, "_reuse_verified", return_value=None),
            patch.object(
                discovery,
                "_resolve",
                side_effect=discovery.DiscoveryError("Сеть недоступна."),
            ) as lookup,
            patch.object(discovery, "fetch") as asr,
        ):
            with self.assertRaisesRegex(discovery.DiscoveryError, "эпизод найден"):
                discovery._fetch_archive([youtube, twitch], ".", "secrets", None)
            self.assertEqual(lookup.call_count, 2)
            asr.assert_not_called()

    def test_new_proven_scene_precedes_unindexed_work_and_ties_prefer_other_channels(self):
        old = {"platform": "youtube", "title": "GTA", "source_url": "old",
               "channel": "First", "_exclude_windows": [[10, 15]]}
        new = {"platform": "youtube", "title": "GTA", "source_url": "new", "channel": "Second"}
        for fresh_verdict, expected in ((0, old), (1, new)):
            with self.subTest(fresh_verdict=fresh_verdict), (
                patch.object(archive, "cached_passage_status",
                             side_effect=lambda row, focus: 1 if row is old else fresh_verdict)
            ), patch.object(discovery, "_reuse_verified", side_effect=lambda row, *args: row):
                self.assertIs(discovery._fetch_archive([new, old], ".", "general", None), expected)

    def test_used_scenes_allow_another_grounded_episode_in_the_same_replay(self):
        def sample(offset, object_name):
            return [
                {"start": offset + i * 5, "end": offset + i * 5 + 3, "text": v}
                for i, v in enumerate(
                    [
                        f"Behind the lighthouse is the hidden {object_name}.",
                        f"Walk to the entrance beside it.",
                        "Enter the door.",
                        f"The secret {object_name} opened. We found it.",
                    ]
                )
            ]

        cues = sample(100, "room") + sample(600, "tunnel")
        index = {"scan": {"duration": 1000}, "cues": cues}
        first = archive.choose_passage(index, "secrets")
        blocked = [[x["start"], x["end"]] for x in first["ranges"]]
        second = archive.choose_passage(index, "secrets", blocked)
        self.assertTrue(abs(first["start"] - second["start"]) > 400)
        self.assertFalse(
            archive.overlaps(
                second["start"], second["start"] + second["length"], blocked
            )
        )
        blocked.extend([[x["start"], x["end"]] for x in second["ranges"]])
        with self.assertRaises(discovery.DiscoveryError):
            archive.choose_passage(index, "secrets", blocked)

    def test_named_reference_is_not_a_route_or_a_guess(self):
        def index(lines):
            return {
                "scan": {"duration": 100},
                "cues": [
                    {"start": 20 + 3 * i, "end": 23 + 3 * i, "text": text}
                    for i, text in enumerate(lines)
                ],
            }

        transcript = [
            "Look at this.",
            "Emerald Springs Ranch.",
            "That's a Red Dead 2 Easter egg if I've ever seen one.",
            "Emerald Ranch.",
        ]
        plan = archive.choose_passage(index(transcript), "secrets")
        self.assertEqual(plan["kind"], "attributed_reference")
        self.assertNotIn("action", [r["role"] for r in plan["ranges"]])
        with self.assertRaises(discovery.DiscoveryError):
            archive.choose_passage(
                index([transcript[1], "Maybe that's a Red Dead 2 Easter egg."]),
                "secrets",
            )

    def test_merged_intervals_are_half_open_and_malformed_input_is_ignored(self):
        self.assertEqual(
            archive.normalize_windows(
                [
                    [3, 8],
                    [1, 4],
                    [8, 10],
                    [float("nan"), 20],
                    ["bad", 2],
                    [False, 8],
                    [99, 98],
                ]
            ),
            [[1.0, 10.0]],
        )
        self.assertFalse(archive.overlaps(10, 11, [[1, 10]]))
        self.assertTrue(archive.overlaps(9.9, 11, [[1, 10]]))

    def test_worker_can_resume_only_a_render_with_new_scenes(self):
        url = "https://www.youtube.com/watch?v=ABCDEFGHIJK"
        used = {url: [[22.0, 27.0]]}
        source = {"source_kind": "archive", "source_url": url, "duration": 10, "source_start": 20}
        with TemporaryDirectory() as work:
            dest = Path(work)
            edits = iter([23, 42])
            def edit(source, directory, **settings):
                self.assertFalse((dest / "metadata.json").exists())
                start = next(edits)
                root = Path(directory)
                (root / "clip.mp4").write_bytes(str(start).encode())
                (root / "metadata.json").write_text("{}")
                return {"scenes": [{"source_start": start, "source_end": start + 3}],
                        "timings": {}}

            with patch.object(discovery, "discover_and_fetch", return_value=source) as fetch, patch.object(
                editor, "edit_source", side_effect=edit
            ):
                result = editor.produce([], dest, exclude_windows=used)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual((dest / "clip.mp4").read_bytes(), b"42")
            self.assertEqual(json.loads((dest / "metadata.json").read_text()), result)
            self.assertEqual(used, {url: [[22.0, 27.0]]})
