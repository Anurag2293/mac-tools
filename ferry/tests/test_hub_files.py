"""Token file, download naming, and where files from the phone end up."""
import os
import stat
import subprocess
import unittest
from unittest import mock

from hubenv import HubTestCase, ferryd


class LinkToken(HubTestCase):
    def test_first_call_creates_a_long_random_token_with_private_mode(self):
        tok = ferryd.link_token()
        self.assertRegex(tok, r"^[0-9a-f]{64}$")
        self.assertEqual(stat.S_IMODE(ferryd.TOKEN_FILE.stat().st_mode), 0o600)
        self.assertEqual(ferryd.TOKEN_FILE.read_text(), tok + "\n")

    def test_token_is_never_group_or_world_readable_at_any_moment(self):
        old = os.umask(0o022)
        try:
            with mock.patch.object(ferryd.Path, "chmod", lambda *a, **k: None):
                ferryd.link_token()
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(ferryd.TOKEN_FILE.stat().st_mode) & 0o077, 0,
                         "the token file must be created private, not chmod-ed after the fact")

    def test_existing_token_is_reused_and_stripped(self):
        ferryd.TOKEN_FILE.write_text("  secret-token \n")
        self.assertEqual(ferryd.link_token(), "secret-token")
        self.assertEqual(ferryd.TOKEN_FILE.read_text(), "  secret-token \n")

    def test_creates_the_config_directory(self):
        ferryd.LINK_DIR.rmdir()
        ferryd.link_token()
        self.assertTrue(ferryd.TOKEN_FILE.exists())

    def test_two_tokens_differ(self):
        a = ferryd.link_token()
        ferryd.TOKEN_FILE.unlink()
        self.assertNotEqual(a, ferryd.link_token())

    def test_empty_token_file_is_replaced_not_accepted(self):
        ferryd.TOKEN_FILE.write_text("")
        tok = ferryd.link_token()
        self.assertRegex(tok, r"^[0-9a-f]{64}$")
        self.assertEqual(ferryd.TOKEN_FILE.read_text().strip(), tok)

    def test_whitespace_only_token_file_is_replaced(self):
        ferryd.TOKEN_FILE.write_text(" \n\n")
        self.assertRegex(ferryd.link_token(), r"^[0-9a-f]{64}$")


class UniqueDownload(HubTestCase):
    def name(self, raw):
        return ferryd.unique_download(raw).name

    def test_plain_name_goes_to_downloads_and_creates_it(self):
        p = ferryd.unique_download("photo.jpg")
        self.assertEqual(p, self.downloads / "photo.jpg")
        self.assertTrue(self.downloads.is_dir())

    def test_collisions_get_numbered_before_the_extension(self):
        self.downloads.mkdir()
        (self.downloads / "a.txt").touch()
        self.assertEqual(self.name("a.txt"), "a (1).txt")
        (self.downloads / "a (1).txt").touch()
        self.assertEqual(self.name("a.txt"), "a (2).txt")

    def test_collision_without_extension(self):
        self.downloads.mkdir()
        (self.downloads / "README").touch()
        self.assertEqual(self.name("README"), "README (1)")

    def test_double_extension_numbers_before_the_last_one(self):
        self.downloads.mkdir()
        (self.downloads / "x.tar.gz").touch()
        self.assertEqual(self.name("x.tar.gz"), "x.tar (1).gz")

    def test_directories_in_the_name_are_dropped(self):
        for raw in ("../../etc/passwd", "/etc/passwd", "a/b/c.txt", "..\\..\\evil.exe", "C:\\Users\\x\\a.txt", "a/../b.txt"):
            with self.subTest(raw=raw):
                p = ferryd.unique_download(raw)
                self.assertEqual(p.parent, self.downloads)
        self.assertEqual(self.name("../../etc/passwd"), "passwd")
        self.assertEqual(self.name("..\\..\\evil.exe"), "evil.exe")
        self.assertEqual(self.name("a/b/c.txt"), "c.txt")

    def test_leading_dots_are_stripped_so_nothing_hidden_or_relative_is_written(self):
        self.assertEqual(self.name(".bashrc"), "bashrc")
        self.assertEqual(self.name("...hidden.txt"), "hidden.txt")

    def test_names_with_no_usable_part_fall_back(self):
        for raw in ("", ".", "..", "...", "/", "a/", "dir\\", "/..", " "):
            with self.subTest(raw=raw):
                n = self.name(raw)
                self.assertTrue(n == "from-phone" or n == " ", n)
        self.assertEqual(self.name(""), "from-phone")
        self.assertEqual(self.name(".."), "from-phone")
        self.assertEqual(self.name("a/"), "from-phone")

    def test_unicode_and_spaces_survive(self):
        self.assertEqual(self.name("スクリーンショット 1.png"), "スクリーンショット 1.png")
        self.assertEqual(self.name("my file (copy).txt"), "my file (copy).txt")

    def test_shell_and_applescript_metacharacters_stay_inside_the_name(self):
        for raw in ('a"b.txt', "a'b.txt", "$(touch x).txt", "a;b|c.txt", "a`b`.txt", "a\nb.txt"):
            with self.subTest(raw=raw):
                p = ferryd.unique_download(raw)
                self.assertEqual(p.parent, self.downloads)
                self.assertEqual(p.name, raw)

    def test_result_never_overwrites_an_existing_file(self):
        self.downloads.mkdir()
        seen = set()
        for _ in range(5):
            p = ferryd.unique_download("same.bin")
            self.assertNotIn(p, seen)
            seen.add(p)
            p.write_bytes(b"x")
        self.assertEqual(len(list(self.downloads.iterdir())), 5)

    def test_overlong_name_raises_an_os_error_the_link_handler_catches(self):
        with self.assertRaises(OSError):
            ferryd.unique_download("a" * 300 + ".txt").write_bytes(b"x")
    def test_nul_byte_in_name_is_dropped(self):
        self.assertEqual(self.name("a\x00b.txt"), "ab.txt")


class EnvAndTools(HubTestCase):
    def test_module_env_prefers_homebrew_and_forces_utf8(self):
        # ENV is built at import time from os.environ; check the construction rule via the source of truth.
        import importlib.util, importlib.machinery
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            loader = importlib.machinery.SourceFileLoader("ferryd_env_probe", str(ferryd.__file__ if hasattr(ferryd, "__file__") else ""))
            spec = importlib.util.spec_from_loader("ferryd_env_probe", loader)
            m = importlib.util.module_from_spec(spec)
            loader.exec_module(m)
        self.assertEqual(m.ENV["PATH"], "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
        self.assertEqual(m.ENV["LANG"], "en_US.UTF-8")
        self.assertEqual(m.ENV["LC_ALL"], "en_US.UTF-8")

    def test_run_returns_code_and_decoded_output(self):
        (self.state / "clipboard").write_bytes("あ \n".encode() + b"\xff")
        self.assertEqual(ferryd.run("pbpaste"), (0, "あ \n\ufffd"))

    def test_run_maps_timeouts_to_124(self):
        with mock.patch.object(ferryd.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
            self.assertEqual(ferryd.run("pbpaste", timeout=1), (124, ""))


class CommitFile(HubTestCase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(ferryd, "show_received")
        self.shown = p.start()
        self.addCleanup(p.stop)

    def part(self, data=b"data"):
        p = self.root / "x.part"
        p.write_bytes(data)
        return p

    def test_screenshot_goes_to_the_synced_folder_with_its_own_time(self):
        part = self.part()
        ferryd.commit_file("screenshot", "s.png", part, 1_700_000_000_000)
        path = ferryd.SCREENSHOTS / "s.png"
        self.assertEqual(path.read_bytes(), b"data")
        self.assertEqual(path.stat().st_mtime, 1_700_000_000)
        self.assertFalse(part.exists())
        self.shown.assert_not_called()      # ferry-peek watches the folder itself

    def test_screenshot_that_is_already_here_is_not_duplicated(self):
        ferryd.commit_file("screenshot", "s.png", self.part(), None)
        part = self.part()
        ferryd.commit_file("screenshot", "s.png", part, None)
        self.assertEqual([p.name for p in ferryd.SCREENSHOTS.iterdir()], ["s.png"])
        self.assertFalse(part.exists())

    def test_different_screenshot_with_the_same_name_is_numbered(self):
        ferryd.commit_file("screenshot", "s.png", self.part(b"one"), None)
        ferryd.commit_file("screenshot", "s.png", self.part(b"other"), None)
        self.assertEqual((ferryd.SCREENSHOTS / "s.png").read_bytes(), b"one")
        self.assertEqual((ferryd.SCREENSHOTS / "s (1).png").read_bytes(), b"other")

    def test_shared_file_goes_to_downloads_and_is_shown(self):
        ferryd.commit_file("file", "../../a.txt", self.part(), None)
        self.assertEqual((self.downloads / "a.txt").read_bytes(), b"data")
        self.shown.assert_called_once_with(self.downloads / "a.txt")

    def test_hostile_screenshot_name_stays_in_the_folder(self):
        ferryd.commit_file("screenshot", "../../.ssh/x.png", self.part(), None)
        self.assertEqual([p.name for p in ferryd.SCREENSHOTS.iterdir()], ["x.png"])

    def test_have_file_only_for_screenshots_of_the_same_size(self):
        ferryd.commit_file("screenshot", "s.png", self.part(b"1234"), None)
        self.assertTrue(ferryd.have_file({"kind": "screenshot", "name": "s.png", "length": 4}))
        self.assertFalse(ferryd.have_file({"kind": "screenshot", "name": "s.png", "length": 5}))
        self.assertFalse(ferryd.have_file({"kind": "screenshot", "name": "t.png", "length": 4}))
        self.assertFalse(ferryd.have_file({"kind": "file", "name": "s.png", "length": 4}))


if __name__ == "__main__":
    unittest.main()
