"""Link: message dispatch, requests to the phone, status, and app updates, over a pretend relay."""
import hashlib
import sys
import threading
import unittest
from unittest import mock

from hubenv import HUB_PATH, HubTestCase, ferryd

sys.path.insert(0, str(HUB_PATH.parent))
from relay import Refused  # noqa: E402


class FakeRelay:
    """Stands in for relay.RelayLink; `answer(hdr)` plays the phone."""

    def __init__(self, answer=None):
        self.ready = self.online = True
        self.queued = 0
        self.info = {"model": "Pixel 7 Pro", "app": 5}
        self.answer = answer
        self.sent, self.files = [], []
        self.file_result = True

    def send(self, hdr, data=None):
        if not self.ready:
            return False
        self.sent.append((hdr, data))
        if self.answer:
            self.answer(hdr)
        return True

    def send_file(self, path, kind, fid, **extra):
        self.files.append((path, kind, fid))
        if isinstance(self.file_result, Exception):
            raise self.file_result
        return self.file_result


class LinkCase(HubTestCase):
    def setUp(self):
        super().setUp()
        self.state_obj = ferryd.State()
        self.link = ferryd.Link(self.state_obj)


class Dispatch(LinkCase):
    def setUp(self):
        super().setUp()
        self.shown = []
        for name, side in (("show_text", lambda t, s=False: self.shown.append(("text", t, s))),
                           ("show_received", lambda p: self.shown.append(("file", p)))):
            p = mock.patch.object(ferryd, name, side)
            p.start()
            self.addCleanup(p.stop)

    def clipboard(self):
        p = self.state / "clipboard"
        return p.read_text() if p.exists() else None

    def test_unknown_type_is_logged(self):
        self.link._dispatch({"t": "weird"}, None)
        self.assertIn("link: unknown message weird", self.log_text())

    def test_missing_type_is_logged_as_none(self):
        self.link._dispatch({}, None)
        self.assertIn("unknown message None", self.log_text())

    def test_clip_sets_mac_clipboard_and_shows_a_card(self):
        self.link._dispatch({"t": "clip", "text": "hello"}, None)
        self.assertEqual(self.clipboard(), "hello")
        self.assertEqual(self.state_obj.synced, "hello")
        self.assertEqual(self.shown, [("text", "hello", False)])

    def test_clip_sensitive_flag_is_forwarded(self):
        self.link._dispatch({"t": "clip", "text": "pw", "sensitive": True}, None)
        self.assertEqual(self.shown, [("text", "pw", True)])
        self.assertIn("sensitive", self.log_text())
        self.assertNotIn("pw'", self.log_text())

    def test_clip_echo_and_empty_are_dropped(self):
        self.link._dispatch({"t": "clip", "text": "same"}, None)
        self.link._dispatch({"t": "clip", "text": "same"}, None)
        self.link._dispatch({"t": "clip", "text": ""}, None)
        self.link._dispatch({"t": "clip"}, None)
        self.assertEqual(len(self.shown), 1)

    def test_clip_text_is_logged_by_length_only(self):
        self.link._dispatch({"t": "clip", "text": "super secret value"}, None)
        self.assertNotIn("super secret", self.log_text())
        self.assertIn("18 chars", self.log_text())

    def test_clip_img_is_written_and_synced_text_refreshed(self):
        with mock.patch.object(ferryd, "mac_set_image") as msi:
            self.link._dispatch({"t": "clip_img", "mime": "image/jpeg"}, b"JPEGDATA")
        msi.assert_called_once_with(b"JPEGDATA", "image/jpeg")
        self.assertIn("image, 8 bytes", self.log_text())

    def test_clip_img_defaults_to_png(self):
        with mock.patch.object(ferryd, "mac_set_image") as msi:
            self.link._dispatch({"t": "clip_img"}, b"x")
        msi.assert_called_once_with(b"x", "image/png")

    def test_clip_img_that_we_sent_ourselves_is_not_echoed_back(self):
        self.state_obj.sent_image = hashlib.sha256(b"PNG").digest()
        with mock.patch.object(ferryd, "mac_set_image") as msi:
            self.link._dispatch({"t": "clip_img"}, b"PNG")
        msi.assert_not_called()

    def test_clip_img_records_pasteboard_change_count_to_ignore_it(self):
        with mock.patch.object(ferryd, "mac_set_image"), mock.patch.object(ferryd, "change_count", lambda: 77):
            self.link._dispatch({"t": "clip_img"}, b"x")
        self.assertEqual(self.state_obj.own_change, 77)

    def test_clip_img_without_data_is_reported_unknown(self):
        # Pinned: a clip_img frame with no body falls through to the unknown-message log line.
        self.link._dispatch({"t": "clip_img"}, None)
        self.assertIn("unknown message clip_img", self.log_text())

    def test_file_is_saved_to_downloads_and_previewed(self):
        self.link._dispatch({"t": "file", "name": "a.txt"}, b"content")
        path = self.downloads / "a.txt"
        self.assertEqual(path.read_bytes(), b"content")
        self.assertEqual(self.shown, [("file", path)])
        self.assertIn(f"phone -> Mac file {path}", self.log_text())

    def test_second_file_with_same_name_gets_a_number(self):
        self.link._dispatch({"t": "file", "name": "a.txt"}, b"one")
        self.link._dispatch({"t": "file", "name": "a.txt"}, b"two")
        self.assertEqual((self.downloads / "a.txt").read_bytes(), b"one")
        self.assertEqual((self.downloads / "a (1).txt").read_bytes(), b"two")

    def test_hostile_file_name_cannot_escape_downloads(self):
        self.link._dispatch({"t": "file", "name": "../../.ssh/authorized_keys"}, b"ssh-rsa AAA")
        self.assertEqual([p.name for p in self.downloads.iterdir()], ["authorized_keys"])
        self.assertFalse((self.root / ".ssh").exists())

    def test_file_without_name_is_called_from_phone(self):
        self.link._dispatch({"t": "file"}, b"x")
        self.assertTrue((self.downloads / "from-phone").exists())

    def test_empty_file_is_reported_unknown(self):
        # Pinned: a zero-byte file is not saved; the frame has no body, so it hits the unknown branch.
        self.link._dispatch({"t": "file", "name": "empty.txt"}, None)
        self.assertFalse((self.downloads / "empty.txt").exists())
        self.assertIn("unknown message file", self.log_text())

    def test_shot_reply_completes_the_pending_request(self):
        entry = [threading.Event(), None, None]
        self.link.pending["abc"] = entry
        self.link._dispatch({"t": "shot", "id": "abc", "ok": True}, b"PNG")
        self.assertTrue(entry[0].is_set())
        self.assertEqual((entry[1], entry[2]), (b"PNG", None))

    def test_shot_failure_carries_the_error(self):
        entry = [threading.Event(), None, None]
        self.link.pending["abc"] = entry
        self.link._dispatch({"t": "shot", "id": "abc", "ok": False, "err": "secure screen"}, None)
        self.assertEqual((entry[1], entry[2]), (None, "secure screen"))
        self.assertTrue(entry[0].is_set())

    def test_shot_failure_without_message_says_failed(self):
        entry = [threading.Event(), None, None]
        self.link.pending["abc"] = entry
        self.link._dispatch({"t": "shot", "id": "abc"}, None)
        self.assertEqual(entry[2], "failed")

    def test_shot_for_unknown_or_expired_id_is_ignored(self):
        self.link._dispatch({"t": "shot", "id": "nobody", "ok": True}, b"PNG")
        self.link._dispatch({"t": "shot", "ok": True}, b"PNG")
        self.assertEqual(self.link.pending, {})

    def test_shot_ok_without_data_is_reported_as_no_error_and_no_png(self):
        # Pinned: ok=true with no body yields (None, None); serve_control then answers "err None".
        entry = [threading.Event(), None, None]
        self.link.pending["abc"] = entry
        self.link._dispatch({"t": "shot", "id": "abc", "ok": True}, None)
        self.assertEqual((entry[1], entry[2]), (None, None))


class Screenshot(LinkCase):
    def test_not_connected(self):
        self.assertEqual(self.link.screenshot(), (None, "phone app not connected"))
        self.assertEqual(self.link.pending, {})

    def test_request_ids_are_unique_and_twelve_hex_chars(self):
        ids = []
        orig = self.link.send
        self.link.send = lambda hdr, data=None: (ids.append(hdr["id"]), False)[1]
        for _ in range(20):
            self.link.screenshot()
        self.link.send = orig
        self.assertEqual(len(set(ids)), 20)
        self.assertTrue(all(len(i) == 12 and int(i, 16) >= 0 for i in ids))

    def reply(self, data=None, **fields):
        """The phone answers every request at once."""
        self.link.relay = FakeRelay(lambda hdr: self.link._dispatch({**fields, "t": hdr["t"], "id": hdr["id"]}, data))

    def test_roundtrip(self):
        self.reply(b"PNG", ok=True)
        self.assertEqual(self.link.screenshot(), (b"PNG", None))
        self.assertEqual(self.link.pending, {})

    def test_phone_reports_failure(self):
        self.reply(ok=False, err="no service")
        self.assertEqual(self.link.screenshot(), (None, "no service"))

    def test_timeout_cleans_up_and_a_late_reply_is_ignored(self):
        self.link.relay = FakeRelay()
        self.assertEqual(self.link.screenshot(timeout=0.05), (None, "timed out waiting for the phone"))
        self.assertEqual(self.link.pending, {})
        self.link._dispatch({"t": "shot", "id": self.link.relay.sent[0][0]["id"], "ok": True}, b"LATE")
        self.assertEqual(self.link.pending, {})

    def test_two_requests_in_flight_get_their_own_answers(self):
        waiting, both, results = [], threading.Event(), {}

        def answer(hdr):
            waiting.append(hdr["id"])
            if len(waiting) == 2:
                both.set()

        self.link.relay = FakeRelay(answer)
        threads = [threading.Thread(target=lambda n=n: results.update({n: self.link.screenshot(timeout=5)})) for n in (1, 2)]
        for t in threads:
            t.start()
        self.assertTrue(both.wait(5))
        for sid in reversed(waiting):
            self.link._dispatch({"t": "shot", "id": sid, "ok": True}, sid.encode())
        for t in threads:
            t.join()
        self.assertEqual({r[0] for r in results.values()}, {i.encode() for i in waiting})

    def test_adb_port(self):
        self.reply(port=41234)
        self.assertEqual(self.link.adb_port(), (41234, None))
        self.reply(err="Wi-Fi is off")
        self.assertEqual(self.link.adb_port(), (None, "Wi-Fi is off"))


class Status(LinkCase):
    def test_without_a_relay(self):
        self.assertFalse(self.link.connected)
        self.assertFalse(self.link.send({"t": "clip"}))
        self.assertEqual(self.link.status(), "disconnected")
        self.assertEqual(self.link.relay_status(), "not set up (ferry relay deploy)")
        self.assertEqual(self.link.sync_status(), "offline")

    def test_start_without_a_relay_url_stays_off(self):
        self.link.start()
        self.assertIsNone(self.link.relay)
        self.assertIn("relay: not set up", self.log_text())

    def test_with_a_phone(self):
        r = self.link.relay = FakeRelay()
        self.assertEqual(self.link.status(), "connected Pixel 7 Pro (app 5)")
        self.assertEqual(self.link.relay_status(), "online")
        for queued, want in ((None, "syncing"), (2, "syncing"), (0, "synced")):
            r.queued = queued
            self.assertEqual(self.link.sync_status(), want)
        r.ready = r.online = False
        self.assertEqual((self.link.status(), self.link.relay_status(), self.link.sync_status()),
                         ("disconnected", "offline", "offline"))


class UpdateApp(LinkCase):
    def setUp(self):
        super().setUp()
        self.link.relay = FakeRelay()
        ferryd.APP_UPDATE.parent.mkdir()

    def build(self, version):
        ferryd.APP_UPDATE_VERSION.write_text(f"{version}\n")

    def test_waits_for_the_phone(self):
        self.link.relay.ready = False
        self.assertEqual(self.link.update_app(), "waiting for the phone")

    def test_nothing_to_send(self):
        self.assertEqual(self.link.update_app(), "no update")
        self.build(5)
        self.assertEqual(self.link.update_app(), "up to date (5)")
        self.assertEqual(self.link.relay.files, [])

    def test_newer_build_is_sent_and_remembered(self):
        self.build(6)
        self.assertTrue(self.link.update_app().startswith("sent 6"))
        self.assertEqual(self.link.relay.files, [(ferryd.APP_UPDATE, "apk", "apk-6")])
        self.assertEqual(ferryd.APP_UPDATE_SENT.read_text(), "6")

    def test_declined_update_is_offered_again_only_when_asked(self):
        self.build(6)
        self.link.update_app()
        self.assertEqual(self.link.update_app({}), "already sent")
        self.assertTrue(self.link.update_app().startswith("sent 6"))

    def test_interrupted_update_is_retried_on_reconnect(self):
        self.build(6)
        self.link.relay.file_result = False
        self.assertIn("interrupted", self.link.update_app())
        self.link.relay.file_result = True
        self.assertTrue(self.link.update_app({}).startswith("sent 6"))

    def test_refusal_says_why(self):
        self.build(6)
        self.link.relay.file_result = Refused("off")
        self.assertEqual(self.link.update_app(), "not sent: off")


if __name__ == "__main__":
    unittest.main()
