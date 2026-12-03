import unittest
from unittest.mock import patch
import time

from . import discovery


class SearchTests(unittest.TestCase):
    def test_valid_channels_are_not_video_or_external_links(self):
        self.assertEqual(discovery._channel({"platform": "youtube", "handle": "@IGN"}), ("youtube", "IGN"))
        self.assertEqual(discovery._channel({"platform": "twitch", "url": "https://twitch.tv/PGL"}), ("twitch", "PGL"))
        with self.assertRaises(discovery.DiscoveryError):
            discovery._channel({"platform": "twitch", "url": "https://example.test/pgl"})

        with self.assertRaises(discovery.DiscoveryError):
            discovery._channel({"platform":"youtube","url":"https://www.youtube.com/watch?v=abc123"})
        with self.assertRaises(discovery.DiscoveryError):
            discovery._channel({"platform":"twitch","url":"https://www.twitch.tv/pgl/clip/123"})

    def test_reject_upcoming_old_and_duplicate_candidates(self):
        now = int(time.time())
        base = {"url": "https://www.twitch.tv/pgl/clip/Fresh-moment", "title": "jks 1v4",
                "duration": 33, "timestamp": now, "view_count": 340}
        old = {**base, "url": "https://www.twitch.tv/pgl/clip/Old-moment", "timestamp": now - 86400*45}
        later = {**base, "url": "https://www.twitch.tv/pgl/clip/Awaiting", "live_status": "is_upcoming"}
        with patch.object(discovery, "_list_page", return_value=[base, base, old, later]):
            rows = discovery.discover([{"platform":"twitch", "handle":"pgl"}],source_mode="clips")
            self.assertEqual([r["source_url"] for r in rows], [base["url"]])
            with self.assertRaises(discovery.DiscoveryError):
                discovery.discover([{"platform":"twitch","handle":"pgl"}], [base["url"]],source_mode="clips")

    def test_cross_channel_search_only_keeps_recent_public_videos(self):
        row = {"url":"https://www.youtube.com/watch?v=dQw4w9WgXcQ","title":"Игровой момент",
               "timestamp":int(time.time()),"view_count":1203,"channel":"Test","duration":28}
        items = [row, {**row, "live_status":"is_live"}, {**row, "timestamp":int(time.time())-12*86400}]
        with patch.object(discovery,"_list_page",return_value=items):
            recent = discovery._popular_gaming_videos()
        self.assertEqual(len(recent),1)
        self.assertEqual((recent[0]["channel"], recent[0]["views"]), ("Test",1203))

    def test_secret_is_an_observed_topic_not_just_a_game_or_sponsor(self):
        for title in ["Counter-Strike: jks 1v4","GTA VI racing","Team Secret vs G2: Counter-Strike",
                      "GTA 6: no easter eggs", "Пасхалки в фильме про Санту"]:
            self.assertIsNone(discovery.secret_evidence({"title":title}), title)
        self.assertIsNone(discovery.secret_evidence({"title":"GTA 6 Gameplay",
                            "description":"For more Easter eggs and secrets, subscribe to this channel."}))
        result = discovery.secret_evidence({"title":"GTA 6 разбор",
                            "description":"Игрок нашёл скрытую комнату рядом с маяком."})
        self.assertEqual(result["field"],"description")
        self.assertIn("маяком",result["excerpt"])

    def test_secrets_never_falls_back_to_unrelated_or_outside_channels(self):
        row={"title":"jks 1v4","url":"https://www.twitch.tv/pgl/clip/Actual","duration":30}
        with patch.object(discovery,"_list_page",return_value=[row]), patch.object(
            discovery,"_popular_gaming_videos",side_effect=AssertionError("Global search for selected channel")):
            with self.assertRaisesRegex(discovery.DiscoveryError,"нет подтверждённой темы"):
                discovery.discover([{"platform":"twitch","handle":"pgl"}],focus="secrets",source_mode="clips")
            self.assertEqual(len(discovery.discover([{"platform":"twitch","handle":"pgl"}],source_mode="clips")),1)

    def test_caption_anchor_rejects_outro_and_uses_specific_title_words(self):
        title="GTA 6: lighthouse secret"
        def cues(*parts):
            return [{"tStartMs":i*1000,"segs":[{"utf8":part}]} for i,part in enumerate(parts)]
        self.assertIsNone(discovery._caption_evidence(cues("Our lighthouse guides,",
                    "Easter eggs and even a full walkthrough. Subscribe."), title))
        anchor=discovery._caption_evidence(cues("Look at the lighthouse.","Behind it is the secret room."), title)
        self.assertEqual(anchor["field"], "captions")
        self.assertIn("lighthouse",anchor["excerpt"])

    def test_focused_fallback_includes_short_channel_feed_before_inaccessible_global_hits(self):
        rows=[{"platform":"youtube","kind":"video","channel":"Search","source_url":str(i),
               "duration":150,"catalog":"search"} for i in range(5)]
        direct={**rows[0],"source_url":"channel-source","channel":"IGN","catalog":"channel"}
        with patch.object(discovery,"discover",return_value=[*rows,direct]), patch.object(
              discovery,"fetch",return_value={"path":"actual.mp4"}) as fetch:
            discovery.discover_and_fetch([], ".", focus="secrets",source_mode="clips")
            self.assertEqual(fetch.call_args.args[0],direct)

    def test_long_secret_replay_requires_timed_evidence(self):
        info={"title":"GTA 6 secrets","duration":5500, "categories":["Gaming"],
              "chapters":[{"title":"Introduction", "start_time":0},
                          {"title":"Lighthouse Easter egg", "start_time":1532}]}
        anchor = discovery._topic_anchor(info)
        self.assertEqual((anchor["field"],anchor["start"]),("chapter",1532))
        self.assertEqual(discovery._bounds({**info,"topic_anchor":anchor},48,"secrets")[0],1532)
        with self.assertRaisesRegex(discovery.DiscoveryError,"привязка"):
            discovery._bounds(info,48,"secrets")

    def test_public_peak_selected_and_window_bounded(self):
        info = {"duration": 1000, "heatmap": [{"value": 0.3, "start_time": 70},
                                             {"value": 1, "start_time": 995}]}
        start, length, reason = discovery._bounds(info, 100)
        self.assertEqual((start, length), (900, 100))
        self.assertIn("просмотров", reason)
        self.assertEqual(discovery._bounds({"duration": 19}, 100)[:2], (0,19))

    def test_fallback_across_platforms_on_unavailable_recording(self):
        rows = [{"platform":"youtube","channel":"IGN","source_url":"first", "kind":"video"},
                {"platform":"youtube","channel":"IGN","source_url":"next", "kind":"video"},
                {"platform":"twitch","channel":"pgl","source_url":"usable", "kind":"clip"}]
        with patch.object(discovery,"discover",return_value=rows), patch.object(
            discovery,"fetch",side_effect=[discovery.DiscoveryError("Доступ ограничен"), {"path":"usable.mp4"}]
        ) as fetch:
            self.assertEqual(discovery.discover_and_fetch([], ".",source_mode="clips"), {"path":"usable.mp4"})
            self.assertEqual(fetch.call_args_list[1].args[0]["source_url"], "usable")


if __name__ == "__main__":
    unittest.main()
