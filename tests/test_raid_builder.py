"""Offline release checks. Run: python -m unittest -v tests.test_raid_builder"""

import csv
import json
import sys
import tempfile
import unittest
from collections import Counter
from copy import deepcopy
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

import raid_builder as rb
import raid_helper as rh
import raid_recruitment as rr
from player_profiles import ProfileStore, restrict_overrides
from raid_editor import RosterEditor
from raid_gui_worker import run, serialize_result, validate_recruits

ROOT = Path(__file__).resolve().parent.parent


def config():
    return json.loads((ROOT / "config" / "config.json").read_text())


def row(i, role, cls, spec, **marks):
    return dict(
        player=str(i),
        character=f"P{i}",
        role=role,
        **{"class": cls},
        spec=spec,
        **{"profile_id_stable": "yes", **marks},
    )


def snapshot(rows):
    """Signups handed straight to the worker, as a loaded team week does."""
    return dict(rows=deepcopy(rows), event_sources={})


def demo_rows():
    with open(ROOT / "tests" / "fixtures" / "example_signups.csv", newline="") as f:
        return [dict(r, profile_id_stable="yes") for r in csv.DictReader(f)]


class RaidHelperOnly(unittest.TestCase):
    def test_legacy_profiles_preserved_but_unavailable(self):
        from player_profiles import eligible_identity
        from raid_discord import discord_ids
        from raid_wcl import signup_targets

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "profiles.json"
            legacy = {"old": {"notes": "keep exactly", "wcl_records": [{"old": True}]}}
            relations = [{"a": "old", "b": "another", "kind": "prefer"}]
            doc = dict(
                version=1,
                profiles={"csv": legacy, "demo": legacy, "empty": {}},
                relationships={"csv": relations, "demo": relations, "empty": []},
            )
            p.write_text(json.dumps(doc))
            store = ProfileStore(p)
            r = row(1, "dps", "mage", "fire", n1_10="yes", profile_id_stable="yes")
            for source in ("csv", "demo"):
                self.assertIsNone(eligible_identity(r, source))
                self.assertEqual(signup_targets([r], source, config()), [])
                with self.assertRaises(ValueError):
                    store.wcl_cache(source)
                with self.assertRaises(ValueError):
                    store.relationship_pairs(source)
                with self.assertRaises(ValueError):
                    store.observe([r], source, config()["nights"], config()["raids"])
            store.observe([r], "raid-helper", config()["nights"], config()["raids"])
            saved = json.loads(p.read_text())
            self.assertEqual(set(saved["profiles"]), {"raid-helper", "csv", "demo"})
            for source in ("csv", "demo"):
                self.assertEqual(saved["profiles"][source], legacy)
                self.assertEqual(saved["relationships"][source], relations)
            self.assertEqual(
                discord_ids(
                    dict(
                        profile_source="csv",
                        planning_rows=[dict(player="1", discord_id="123456789012345678")],
                    )
                ),
                {},
            )
            self.assertEqual(
                discord_ids(
                    dict(
                        profile_source="raid-helper",
                        planning_rows=[dict(player="123456789012345678", profile_id_stable="yes")],
                    )
                ),
                {"123456789012345678": "123456789012345678"},
            )


class SharedSignupNormalization(unittest.TestCase):
    def test_role_aliases_match_optimizer_and_wcl(self):
        from raid_signup_profiles import SIGNED
        from raid_wcl import signup_targets

        c = config()
        rows = [row(i, "d", "mage", "fire", n1_10=mark) for i, mark in enumerate(sorted(SIGNED))]
        players = rb.players_from_rows(rows, c["nights"], c["raids"])
        targets = signup_targets(rows, "raid-helper", c)
        self.assertEqual({p.name for p in players if p.avail}, {uid for uid, _ in targets})
        self.assertTrue(all(target["role"] == "dps" for _, target in targets))

    def test_invalid_input_raises_value_error_not_system_exit(self):
        c = config()
        valid = row(1, "dps", "mage", "fire", n1_10="yes")
        for rows, message in (
            ([valid, valid], "Duplicate player row"),
            ([dict(valid, role="bad")], "Unknown role"),
            ([dict(valid, n1_10_role="bad")], "Unknown role"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    rb.players_from_rows(rows, c["nights"], c["raids"])

    def test_gui_class_options_follow_profile_validation(self):
        from player_profiles import validate_offspecs
        from raid_gui import CLASSES

        for role, choices in CLASSES.items():
            for cls, spec in choices:
                mapping = {cls.lower(): {role.lower(): spec.lower()}}
                self.assertEqual(validate_offspecs(mapping), mapping)


class WarcraftLogs(unittest.TestCase):
    def target(self, role="dps", cls="mage", spec="fire", raid="10"):
        return dict(signup_name="Alias", **{"class": cls}, spec=spec, role=role, raid_type=raid)

    def client(self, payload):
        from raid_wcl import WCLClient

        transport = mock.Mock(side_effect=[{"access_token": "test-token"}, payload])
        return WCLClient("id", "secret", transport), transport

    def payload(self, cls=4, rankings=None):
        if rankings is None:
            rankings = dict(
                rankings=[{"totalKills": 3}],
                bestPerformanceAverage=94.5,
                medianPerformanceAverage=72.3,
            )
        return {
            "data": {
                "characterData": {
                    "character": {
                        "id": 123,
                        "name": "Real Name",
                        "classID": cls,
                        "zoneRankings": rankings,
                    }
                }
            }
        }

    def test_private_credentials_first_launch_save_load_and_empty(self):
        from raid_wcl import (
            CREDENTIALS_FILE,
            CREDENTIALS_TEST_MARKER,
            load_local_credentials,
            local_credentials_enabled,
            save_local_credentials,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "dev").mkdir()
            (root / "data").mkdir()
            path = root / "data" / CREDENTIALS_FILE
            (root / "dev" / CREDENTIALS_TEST_MARKER).touch()
            self.assertTrue(local_credentials_enabled(root))
            self.assertEqual(load_local_credentials(root, {}), ("", "", ""))
            self.assertFalse(path.exists())
            for raw in ("", "  \n", "{}", '{"client_id":"","client_secret":""}'):
                path.write_text(raw, encoding="utf-8")
                self.assertEqual(load_local_credentials(root, {}), ("", "", ""))
            save_local_credentials("example-id", "example-secret", root)
            saved = path.read_text()
            self.assertEqual(json.loads(saved)["format"], "fernet-v1")
            self.assertIn("encrypted_credentials", json.loads(saved))
            self.assertNotIn("example-id", saved)
            self.assertNotIn("example-secret", saved)
            self.assertEqual(load_local_credentials(root, {}), ("example-id", "example-secret", ""))
            self.assertEqual(
                sorted(p.name for p in (root / "data").iterdir()),
                [CREDENTIALS_FILE],
            )
            save_local_credentials("", "", root)
            self.assertEqual(load_local_credentials(root, {}), ("", "", ""))

    def test_private_credentials_malformed_recovery_and_deployment_disabled(self):
        from raid_wcl import (
            CREDENTIALS_FILE,
            CREDENTIALS_TEST_MARKER,
            load_local_credentials,
            local_credentials_enabled,
            save_local_credentials,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "dev").mkdir()
            (root / "data").mkdir()
            path = root / "data" / CREDENTIALS_FILE
            (root / "dev" / CREDENTIALS_TEST_MARKER).touch()
            for raw in ("not JSON", "[]", '{"client_id":42}', '{"client_secret":null}'):
                path.write_text(raw, encoding="utf-8")
                ident, secret, warning = load_local_credentials(root, {})
                self.assertEqual((ident, secret), ("", ""))
                self.assertIn("Malformed", warning)
                self.assertNotIn(raw, warning)
            save_local_credentials("example-id", "example-secret", root)
            expected = path.read_bytes()
            (root / "dev" / CREDENTIALS_TEST_MARKER).unlink()
            self.assertFalse(local_credentials_enabled(root))
            self.assertEqual(load_local_credentials(root, {}), ("", "", ""))
            with self.assertRaises(ValueError):
                save_local_credentials("changed", "changed", root)
            self.assertEqual(path.read_bytes(), expected)
            env = dict(WCL_CLIENT_ID="env-id", WCL_CLIENT_SECRET="env-secret")
            self.assertEqual(load_local_credentials(root, env), ("env-id", "env-secret", ""))

    def test_credential_encryption_migration_and_tampering(self):
        import base64

        from raid_wcl import (
            CREDENTIALS_FILE,
            CREDENTIALS_TEST_MARKER,
            load_local_credentials,
            save_local_credentials,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "dev").mkdir()
            (root / "data").mkdir()
            path = root / "data" / CREDENTIALS_FILE
            (root / "dev" / CREDENTIALS_TEST_MARKER).touch()
            old = json.dumps(dict(client_id="example-id", client_secret="example-secret"))
            path.write_text(old)
            ident, secret, warning = load_local_credentials(root, {})
            self.assertEqual((ident, secret), ("example-id", "example-secret"))
            self.assertIn("unencrypted", warning)
            self.assertEqual(path.read_text(), old)
            save_local_credentials(ident, secret, root)
            first = path.read_bytes()
            self.assertEqual(load_local_credentials(root, {}), (ident, secret, ""))
            save_local_credentials(ident, secret, root)
            self.assertNotEqual(first, path.read_bytes())
            encoded = json.loads(path.read_text())["encrypted_credentials"]
            modified = bytearray(base64.urlsafe_b64decode(encoded))
            modified[-1] ^= 1  # Alter the authentication tag of an otherwise valid token.
            for broken in (
                dict(
                    format="fernet-v1",
                    encrypted_credentials=base64.urlsafe_b64encode(modified).decode(),
                ),
                dict(format="fernet-v1", encrypted_credentials="damaged"),
                dict(format="unknown", encrypted_credentials="damaged"),
                dict(format="fernet-v1", encrypted_credentials=None),
                dict(format="fernet-v1", client_id=ident, client_secret=secret),
            ):
                path.write_text(json.dumps(broken))
                a, b, warning = load_local_credentials(root, {})
                self.assertEqual((a, b), ("", ""))
                self.assertIn("Malformed", warning)
                self.assertNotIn(secret, warning)
            save_local_credentials("üser", "secret 🔑", root)
            self.assertEqual(load_local_credentials(root, {}), ("üser", "secret 🔑", ""))

    def test_private_credentials_ui_save_explicit(self):
        from raid_wcl_ui import WCLDialog

        dialog = WCLDialog.__new__(WCLDialog)
        dialog.client_id = mock.Mock()
        dialog.client_id.get.return_value = "example-id"
        dialog.secret = mock.Mock()
        dialog.secret.get.return_value = "example-secret"
        dialog.credential_status = mock.Mock()
        dialog.window = mock.Mock()
        with (
            mock.patch("raid_wcl_ui.save_local_credentials") as save,
            mock.patch("raid_wcl_ui.messagebox.askyesno", return_value=False) as confirm,
        ):
            dialog.save_credentials()
            save.assert_not_called()
            dialog.credential_status.set.assert_not_called()
            self.assertIn("encrypted using a shared application key", confirm.call_args.args[1])
            self.assertIn("casual inspection", confirm.call_args.args[1])
            self.assertEqual(confirm.call_args.kwargs["default"], "no")
            self.assertEqual(confirm.call_args.kwargs["icon"], "warning")
            self.assertIs(confirm.call_args.kwargs["parent"], dialog.window)
            confirm.return_value = True
            dialog.save_credentials()
            save.assert_called_once_with("example-id", "example-secret")
            self.assertIn("Saved locally", dialog.credential_status.set.call_args.args[0])
            save.side_effect = OSError("write error")
            dialog.save_credentials()
            self.assertIn("Could not save", dialog.credential_status.set.call_args.args[0])
            self.assertEqual(confirm.call_count, 3)

    def test_forever_urls_and_scope(self):
        from raid_wcl import character_id, signup_targets

        self.assertEqual(
            character_id("https://forever.warcraftlogs.com/character/id/123?zone=3003"),
            123,
        )
        for bad in (
            "https://www.warcraftlogs.com/character/id/123",
            "https://evil.test/character/id/123",
            "0",
            "-1",
            "https://forever.warcraftlogs.com.evil/character/id/123",
        ):
            with self.assertRaises(ValueError):
                character_id(bad)
        c = config()
        rows = [
            row(
                1,
                "dps",
                "hunter",
                "survival",
                n1_10="yes",
                n2_20="yes",
                n2_20_spec="marksman",
                profile_id_stable="yes",
            ),
            row(2, "dps", "mage", "fire", n1_10="yes", profile_id_stable="no"),
            row(
                3,
                "healer",
                "shaman",
                "restoration",
                n1_10="yes",
                hypothetical="yes",
                profile_id_stable="yes",
            ),
            row(4, "dps", "mage", "fire", n1_10="ABSENT", profile_id_stable="yes"),
        ]
        targets = signup_targets(rows, "raid-helper", c)
        self.assertEqual(
            {(uid, t["raid_type"], t["spec"]) for uid, t in targets},
            {("1", "10", "marksmanship"), ("1", "20", "marksmanship")},
        )
        self.assertEqual(signup_targets(rows, "demo", c), [])

    def test_named_forever_url_spaces_and_id_compatibility(self):
        from raid_wcl import character_reference

        root = "https://forever.warcraftlogs.com/character/us/normal/"
        expected = dict(name="ozzy blinks", serverSlug="normal", serverRegion="US")
        self.assertEqual(character_reference(root + "ozzy blinks"), expected)
        self.assertEqual(character_reference(root + "ozzy%20blinks?zone=3003#rankings"), expected)
        self.assertEqual(character_reference(root + "ozzy%20blinks/"), expected)
        self.assertEqual(character_reference("123"), 123)
        self.assertEqual(
            character_reference("https://forever.warcraftlogs.com/character/id/123?zone=3003"),
            123,
        )
        for bad in (
            root + "name%2Fother",
            root + "name%00",
            root + "name%ZZ",
            root + "name%2520other",
            "https://forever.warcraftlogs.com.evil/character/us/normal/ozzy%20blinks",
            "https://www.warcraftlogs.com/character/us/normal/ozzy%20blinks",
            "http://forever.warcraftlogs.com/character/us/normal/ozzy%20blinks",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                character_reference(bad)

    def test_named_url_resolves_to_verified_numeric_id(self):
        from raid_wcl import API_URL, WCLError

        url = "https://forever.warcraftlogs.com/character/us/normal/ozzy%20blinks"
        data = {
            "data": {
                "characterData": {"character": {"id": 456, "name": "Ozzy Blinks", "classID": 4}}
            }
        }
        client, transport = self.client(data)
        self.assertEqual(
            client.resolve(url, self.target()),
            dict(id=456, name="Ozzy Blinks", server="normal", region="US"),
        )
        self.assertEqual(transport.call_args.args[0], API_URL)
        self.assertEqual(
            json.loads(transport.call_args.args[1])["variables"],
            dict(name="ozzy blinks", serverSlug="normal", serverRegion="US"),
        )
        self.assertEqual(transport.call_args.args[2]["Authorization"], "Bearer test-token")
        for character in (
            {"id": 456, "name": "Ozzy Blinks", "classID": 7},
            {"id": 456, "name": "Wrong Name", "classID": 4},
            {"id": 0, "name": "Ozzy Blinks", "classID": 4},
        ):
            client, _ = self.client({"data": {"characterData": {"character": character}}})
            with self.assertRaises(WCLError):
                client.resolve(url, self.target())

    def test_named_url_exact_case_retry_and_diagnostics(self):
        from raid_wcl import WCLClient, WCLError

        url = "https://forever.warcraftlogs.com/character/us/normal/ozzy%20blinks"
        miss = {"data": {"characterData": {"character": None}}}
        hit = {
            "data": {
                "characterData": {"character": {"id": 456, "name": "Ozzy Blinks", "classID": 4}}
            }
        }
        transport = mock.Mock(side_effect=[{"access_token": "test-token"}, miss, hit])
        client = WCLClient("client-id", "secret", transport)
        self.assertEqual(client.resolve(url, self.target())["id"], 456)
        self.assertEqual(
            json.loads(transport.call_args.args[1])["variables"],
            dict(name="Ozzy Blinks", serverSlug="normal", serverRegion="us"),
        )
        transport = mock.Mock(side_effect=[{"access_token": "test-token"}, miss, miss])
        with self.assertRaisesRegex(WCLError, "no existing character links"):
            WCLClient("client-id", "secret", transport).resolve(url, self.target())
        client, _ = self.client({"errors": [{"message": "Unknown server slug"}]})
        with self.assertRaisesRegex(WCLError, "Unknown server slug"):
            client.resolve(url, self.target())

    def test_api_discovery_uses_verified_existing_link(self):
        from raid_wcl import WCLClient

        url = "https://forever.warcraftlogs.com/character/us/normal/example%20mage"
        miss = {"data": {"characterData": {"character": None}}}
        char = dict(
            id=123,
            name="Example Mage",
            classID=4,
            server=dict(
                id=9,
                name="Normal",
                slug="normal-forever",
                region=dict(slug="us", compactName="US"),
            ),
            guilds=[],
        )
        metadata = {"data": {"characterData": {"c0": char}}}
        transport = mock.Mock(side_effect=[{"access_token": "test-token"}, miss, miss, metadata])
        result = WCLClient("client-id", "secret", transport).resolve(
            url, self.target(), known_ids=[123, 123]
        )
        self.assertEqual(result["id"], 123)
        sent = json.loads(transport.call_args.args[1])
        self.assertEqual(sent["variables"], dict(id0=123))
        self.assertIn("server { id name slug region { slug compactName } }", sent["query"])

    def test_api_discovery_retries_only_actual_server_slug(self):
        from raid_wcl import WCLClient

        url = "https://forever.warcraftlogs.com/character/us/normal/example%20mage"
        miss = {"data": {"characterData": {"character": None}}}
        seed = dict(
            id=123,
            name="Seed",
            classID=4,
            server=dict(
                id=9,
                name="Normal",
                slug="normal-forever",
                region=dict(slug="us", compactName="US"),
            ),
            guilds=[],
        )
        metadata = {"data": {"characterData": {"c0": seed}}}
        hit = {
            "data": {"characterData": {"character": dict(id=456, name="Example Mage", classID=4)}}
        }
        transport = mock.Mock(
            side_effect=[{"access_token": "test-token"}, miss, miss, metadata, hit]
        )
        result = WCLClient("client-id", "secret", transport).resolve(
            url, self.target(), known_ids=[123]
        )
        self.assertEqual(result["id"], 456)
        self.assertEqual(
            json.loads(transport.call_args.args[1])["variables"],
            dict(name="example mage", serverSlug="normal-forever", serverRegion="us"),
        )

    def test_api_discovery_guild_pagination_exact_match_and_conflicts(self):
        from raid_wcl import WCLClient, WCLError

        url = "https://forever.warcraftlogs.com/character/us/normal/example%20mage"
        miss = {"data": {"characterData": {"character": None}}}
        server = dict(id=9, name="Normal", slug="normal", region=dict(slug="us", compactName="US"))
        seed = dict(
            id=123,
            name="Seed",
            classID=4,
            server=server,
            guilds=[dict(id=11, name="Guild")],
        )
        match = dict(id=456, name="Example Mage", classID=4, server=server)
        wrong = dict(match, id=321, server=dict(server, region=dict(slug="eu", compactName="EU")))
        metadata = {"data": {"characterData": {"c0": seed}}}

        def page(rows, more):
            return {"data": {"characterData": {"characters": dict(data=rows, has_more_pages=more)}}}

        for final, valid in (
            ([match], True),
            ([match, dict(match, id=457)], False),
            ([wrong], False),
        ):
            transport = mock.Mock(
                side_effect=[
                    {"access_token": "test-token"},
                    miss,
                    miss,
                    metadata,
                    miss,
                    page([wrong], True),
                    page(final, False),
                ]
            )
            client = WCLClient("client-id", "secret", transport)
            if valid:
                self.assertEqual(client.resolve(url, self.target(), known_ids=[123])["id"], 456)
            else:
                with self.assertRaises(WCLError):
                    client.resolve(url, self.target(), known_ids=[123])
            self.assertEqual(
                json.loads(transport.call_args.args[1])["variables"],
                dict(guild=11, page=2),
            )

    def test_api_discovery_does_not_search_unrelated_realm(self):
        from raid_wcl import WCLClient, WCLError

        url = "https://forever.warcraftlogs.com/character/us/normal/example%20mage"
        miss = {"data": {"characterData": {"character": None}}}
        seed = dict(
            id=123,
            name="Seed",
            classID=4,
            server=dict(
                id=9,
                name="Normal",
                slug="normal",
                region=dict(slug="eu", compactName="EU"),
            ),
            guilds=[dict(id=11, name="Guild")],
        )
        metadata = {"data": {"characterData": {"c0": seed}}}
        transport = mock.Mock(side_effect=[{"access_token": "test-token"}, miss, miss, metadata])
        with self.assertRaisesRegex(WCLError, "none matched requested realm"):
            WCLClient("client-id", "secret", transport).resolve(url, self.target(), known_ids=[123])
        self.assertEqual(transport.call_count, 4)

    def test_ranking_errors_expose_context_and_continue_local_failures(self):
        from raid_wcl import WCLError

        for message, stop in (
            ("Invalid specialization for character", False),
            ("Rate limit reached", True),
            ("No database points remaining", True),
            ("No application points remaining", True),
            ("Cannot query field zoneRankings", True),
        ):
            client, _ = self.client(
                {
                    "data": {"characterData": {"character": {"name": "Real Name"}}},
                    "errors": [{"message": message + " test-token secret"}],
                }
            )
            with self.assertRaises(WCLError) as result:
                client.fetch(123, self.target(raid="20"))
            detail = str(result.exception)
            for expected in (
                "Alias",
                "Real Name",
                "ID 123",
                "Hyjal Summit",
                "Mage / Fire",
                "metric DPS",
                message,
            ):
                self.assertIn(expected, detail)
            self.assertNotIn("test-token", detail)
            self.assertNotIn("secret", detail)
            self.assertEqual(result.exception.stop, stop)

    def test_metadata_cache_reuses_successes_until_expiry_and_isolates_credentials(
        self,
    ):
        from raid_wcl import REPORT_CACHE_SECONDS, WCLClient, WCLRequestCache

        clock = [10.0]
        cache = WCLRequestCache(clock=lambda: clock[0])
        code = "AbCdEfGh12345678"
        payload = {
            "data": {
                "reportData": {
                    "report": dict(
                        code=code,
                        title="Raid",
                        zone=dict(id=3003, name="Barrow Deeps"),
                        rankedCharacters=[dict(id=7, name="Mage", classID=4)],
                    )
                }
            }
        }
        a = mock.Mock(side_effect=[{"access_token": "a"}, payload])
        first = WCLClient("id", "secret", a, cache=cache).report_characters(code)
        first["characters"][0]["name"] = "mutated"
        b = mock.Mock()
        second = WCLClient("id", "secret", b, cache=cache).report_characters(code)
        self.assertEqual(second["characters"][0]["name"], "Mage")
        b.assert_not_called()
        for user, enabled in (("new-id", True), ("id", False)):
            req = mock.Mock(side_effect=[{"access_token": "t"}, payload])
            self.assertEqual(
                WCLClient(
                    user, "secret", req, cache=cache, cache_metadata=enabled
                ).report_characters(code)["characters"][0]["name"],
                "Mage",
            )
            self.assertEqual(req.call_count, 2)
        clock[0] += REPORT_CACHE_SECONDS + 1
        req = mock.Mock(side_effect=[{"access_token": "t"}, payload])
        WCLClient("id", "secret", req, cache=cache).report_characters(code)
        self.assertEqual(req.call_count, 2)

    def test_metadata_errors_not_cached_and_guild_pages_have_distinct_keys(self):
        from raid_wcl import GUILD_CHARACTERS_QUERY, WCLClient, WCLRequestCache

        cache = WCLRequestCache()
        bad = {"errors": [{"message": "No database points remaining"}]}
        page = {"data": {"characterData": {"characters": {"has_more_pages": True, "data": []}}}}
        transport = mock.Mock(side_effect=[{"access_token": "x"}, bad, page, page])
        client = WCLClient("id", "secret", transport, cache=cache)
        self.assertEqual(client._graphql(GUILD_CHARACTERS_QUERY, dict(guild=11, page=1)), bad)
        self.assertEqual(client._graphql(GUILD_CHARACTERS_QUERY, dict(guild=11, page=1)), page)
        self.assertEqual(client._graphql(GUILD_CHARACTERS_QUERY, dict(guild=11, page=1)), page)
        self.assertEqual(transport.call_count, 3)
        client._graphql(GUILD_CHARACTERS_QUERY, dict(guild=11, page=2))
        self.assertEqual(transport.call_count, 4)

    def test_duplicate_rank_queries_share_result_and_forced_refresh_bypasses_shared_cache(
        self,
    ):
        from raid_wcl import WCLClient, WCLRequestCache

        cache = WCLRequestCache()
        t = self.target()
        transport = mock.Mock(side_effect=[{"access_token": "a"}, self.payload(), self.payload()])
        c = WCLClient("id", "secret", transport, cache=cache)
        first = c.fetch(123, t)
        second = c.fetch(123, dict(t, signup_name="Another alias"))
        self.assertEqual(first, second)
        self.assertTrue(c.last_cache_hit)
        self.assertEqual(transport.call_count, 2)
        c.fetch(123, self.target(raid="20"))
        self.assertEqual(transport.call_count, 3)
        b = mock.Mock()
        cached = WCLClient("id", "secret", b, cache=cache).fetch(123, t, reuse_recent=True)
        self.assertEqual(cached["updated_at"], first["updated_at"])
        b.assert_not_called()
        forced = mock.Mock(side_effect=[{"access_token": "b"}, self.payload()])
        WCLClient("id", "secret", forced, cache=cache).fetch(123, t, reuse_recent=False)
        self.assertEqual(forced.call_count, 2)

    def test_recent_parse_requires_fresh_verified_matching_score(self):
        from datetime import timedelta

        from raid_wcl import RECENT_PARSE_SECONDS, recent_parse

        t = self.target()
        client, _ = self.client(self.payload())
        score = client.fetch(123, t)
        now = datetime.fromisoformat(score["updated_at"])
        self.assertTrue(recent_parse(score, t, now))
        self.assertEqual(RECENT_PARSE_SECONDS, 24 * 60 * 60)
        self.assertTrue(recent_parse(score, t, now + timedelta(hours=23, minutes=59)))
        self.assertFalse(recent_parse(score, t, now + timedelta(seconds=RECENT_PARSE_SECONDS)))
        self.assertFalse(recent_parse(score, t, now - timedelta(seconds=1)))
        self.assertFalse(recent_parse(dict(score, verified_class=None), t, now))
        self.assertFalse(recent_parse(score, self.target(raid="20"), now))

    def refresh_dialog(self, records, reuse):
        from raid_wcl_ui import WCLDialog

        d = WCLDialog.__new__(WCLDialog)
        d.running = False
        d.buttons = []
        d.close_btn = mock.Mock()
        d.progress = mock.Mock()
        d.body = mock.Mock()
        d.status = mock.Mock()
        d.window = mock.Mock()
        d.render = mock.Mock()
        d.errors = {}
        d.source = "raid-helper"
        d.targets = [
            (str(i), dict(self.target(), signup_name=f"Player {i}")) for i in range(len(records))
        ]
        d.store = mock.Mock()
        d.store.wcl_record.side_effect = lambda source, uid, target: records[int(uid)]
        d.new_client = mock.Mock()
        d.reuse_recent = mock.Mock()
        d.reuse_recent.get.return_value = reuse
        return d

    def test_quota_exhaustion_stops_batch_and_preserves_saved_rows(self):
        from raid_wcl import WCLQuotaError

        client, _ = self.client(self.payload())
        score = client.fetch(123, self.target())
        d = self.refresh_dialog([dict(character_id=i + 1, score=None) for i in range(4)], False)
        c = d.new_client.return_value
        c.last_cache_hit = False
        c.fetch.side_effect = [
            score,
            WCLQuotaError("No database points remaining"),
            AssertionError("Must not continue"),
        ]
        with mock.patch("raid_wcl_ui.threading.Thread") as thread:
            thread.side_effect = lambda **kw: mock.Mock(start=kw["target"])
            d.refresh(True)
            d.poll()
        self.assertEqual(c.fetch.call_count, 2)
        d.store.save_wcl_score.assert_called_once()
        self.assertEqual((d.saved, d.failed, d.completed, d.total), (1, 1, 2, 4))
        self.assertIn("No database points remaining", d.errors[1])
        self.assertIn("quota exhausted", d.status.set.call_args.args[0])
        self.assertIn("2 not attempted", d.status.set.call_args.args[0])

    def test_refresh_recent_rows_skipped_unless_user_forces(self):
        client, _ = self.client(self.payload())
        score = client.fetch(123, self.target())
        d = self.refresh_dialog([dict(character_id=123, score=score)], True)
        d.refresh(True)
        d.new_client.assert_not_called()
        self.assertIn("No API requests", d.status.set.call_args.args[0])
        d.reuse_recent.get.return_value = False
        c = d.new_client.return_value
        c.fetch.return_value = score
        c.last_cache_hit = False
        with mock.patch("raid_wcl_ui.threading.Thread") as thread:
            thread.side_effect = lambda **kw: mock.Mock(start=kw["target"])
            d.refresh(True)
            d.poll()
        c.fetch.assert_called_once_with(123, d.targets[0][1], reuse_recent=False)
        d.store.save_wcl_score.assert_called_once()

    def test_player_parse_summary_uses_exact_raid_scores_and_identity(self):
        from raid_wcl_ui import parse_table_columns, parse_table_summary

        t = self.target()
        t2 = self.target(raid="20")
        targets = [("1", t), ("1", t2), ("2", t), ("3", self.target(spec="frost"))]
        records = [
            dict(
                character_id=1,
                score=dict(status="ok", median=9.0, best=21.0, character_name="Mage"),
            ),
            dict(
                character_id=1,
                score=dict(status="ok", median=81.0, best=89.0, character_name="Mage"),
            ),
            None,
            dict(
                character_id=3,
                score=dict(status="no_logs", median=None, best=None, character_name="Frost"),
            ),
        ]
        rows = {
            iid: (indices, values)
            for iid, indices, values in parse_table_summary(targets, records, {1: "timeout"})
        }
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows["p:1"][0], [0, 1])
        self.assertEqual(rows["p:1"][1][2:4], ("9.0 / 21.0", "81.0 / 89.0"))
        self.assertIn("failed", rows["p:1"][1][-1])
        self.assertNotEqual(rows["p:1"][1][0], rows["p:2"][1][0])
        self.assertEqual(rows["p:2"][1][2:4], ("Unlinked", "—"))
        self.assertEqual(rows["p:3"][1][2:4], ("No logs", "—"))
        self.assertNotIn("Raid", [label for _, label, _ in parse_table_columns()])

    def test_player_parse_summary_never_picks_best_alt_and_supports_future_zones(self):
        from raid_wcl import ZONES, target_key
        from raid_wcl_ui import parse_table_columns, parse_table_summary

        zones = dict(ZONES, future=(9999, 20, "Future Raid"))
        t = self.target()
        alt = self.target(spec="frost")
        future = dict(t, raid_type="future")
        targets = [("1", t), ("1", alt), ("1", future)]
        records = [
            dict(
                character_id=1,
                score=dict(status="ok", median=50, best=60, character_name="One"),
            ),
            dict(
                character_id=2,
                score=dict(status="ok", median=99, best=100, character_name="Alt"),
            ),
            dict(
                character_id=1,
                score=dict(status="ok", median=45, best=66, character_name="One"),
            ),
        ]
        [(iid, indices, values)] = parse_table_summary(
            targets, records, {}, [("1", target_key(t))], zones
        )
        self.assertEqual(iid, "p:1")
        self.assertEqual(indices, [0, 1, 2])
        self.assertEqual(values[2:6], ("Multiple", "—", "—", "45.0 / 66.0"))
        self.assertIn("Multiple", values[1])
        self.assertEqual(
            [label for _, label, _ in parse_table_columns(zones=zones)][2:],
            ["BD Med/Best", "HS Med/Best", "Onyxia Med/Best", "FR Med/Best", "Status"],
        )

    def test_player_parse_table_sorts_numeric_with_missing_last(self):
        from raid_wcl_ui import parse_sort_rows

        rows = [
            ("a", [0], ("9.1",)),
            ("b", [1], ("100.0",)),
            ("c", [2], ("Multiple",)),
            ("d", [3], ("—",)),
        ]
        self.assertEqual(
            [r[0] for r in parse_sort_rows(rows, 0, numeric=True)], ["a", "b", "c", "d"]
        )
        self.assertEqual(
            [r[0] for r in parse_sort_rows(rows, 0, reverse=True, numeric=True)],
            ["b", "a", "c", "d"],
        )

    def test_combined_parse_table_formats_partial_scores_and_sorts(self):
        from raid_wcl_ui import parse_sort_rows, parse_table_summary

        scores = [
            (9.1, 20),
            (100, 100),
            (9.1, 24),
            (9.1, None),
            (None, 95),
            (None, None),
        ]
        targets = [(str(i), self.target()) for i in range(len(scores) + 1)]
        records = [
            dict(
                character_id=i + 1,
                score=dict(status="ok", median=median, best=best, character_name="Mage"),
            )
            for i, (median, best) in enumerate(scores)
        ] + [None]
        rows = parse_table_summary(targets, records, {})
        self.assertEqual(
            {iid: values[2] for iid, _, values in rows},
            {
                "p:0": "9.1 / 20.0",
                "p:1": "100.0 / 100.0",
                "p:2": "9.1 / 24.0",
                "p:3": "9.1 / —",
                "p:4": "— / 95.0",
                "p:5": "— / —",
                "p:6": "Unlinked",
            },
        )
        self.assertEqual(
            [r[0] for r in parse_sort_rows(rows, 2, combined=True)],
            ["p:0", "p:2", "p:3", "p:1", "p:4", "p:5", "p:6"],
        )
        self.assertEqual(
            [r[0] for r in parse_sort_rows(rows, 2, reverse=True, combined=True)],
            ["p:1", "p:2", "p:0", "p:3", "p:4", "p:5", "p:6"],
        )

    def test_summary_refresh_only_selected_players_underlying_records(self):
        from raid_wcl_ui import WCLDialog

        d = self.refresh_dialog([dict(character_id=i + 1, score=None) for i in range(3)], False)
        d.row_groups = {"p:1": [0, 2], "p:2": [1]}
        d.tree = mock.Mock()
        d.tree.selection.return_value = ("p:1",)
        c = d.new_client.return_value
        c.fetch.return_value = self.client(self.payload())[0].fetch(123, self.target())
        c.last_cache_hit = False
        with mock.patch("raid_wcl_ui.threading.Thread") as thread:
            thread.side_effect = lambda **kw: mock.Mock(start=kw["target"])
            WCLDialog.refresh(d, False)
            d.poll()
        self.assertEqual([call.args[0] for call in c.fetch.call_args_list], [1, 3])
        self.assertEqual(d.store.save_wcl_score.call_count, 2)

    def test_detail_refresh_all_only_refreshes_focused_players(self):
        d = self.refresh_dialog([dict(character_id=i + 1, score=None) for i in range(3)], False)
        d.detailed_view = True
        d.detail_uids = {"1"}
        c = d.new_client.return_value
        c.fetch.return_value = self.client(self.payload())[0].fetch(123, self.target())
        c.last_cache_hit = False
        with mock.patch("raid_wcl_ui.threading.Thread") as thread:
            thread.side_effect = lambda **kw: mock.Mock(start=kw["target"])
            d.refresh(True)
            d.poll()
        self.assertEqual([call.args[0] for call in c.fetch.call_args_list], [2])
        self.assertEqual(d.store.save_wcl_score.call_count, 1)

    def test_wcl_player_summary_and_detail_view_live_tk(self):
        try:
            import tkinter as tk
            from tkinter import ttk
            from types import SimpleNamespace

            from raid_gui import configure_style
            from raid_wcl import signup_targets, target_key
            from raid_wcl_ui import WCLDialog
        except ImportError as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"No graphical display: {e}")
        callback_errors = []
        root.report_callback_exception = lambda *error: callback_errors.append(error)
        try:
            configure_style(root)
            c = config()
            rows = [
                row(1, "dps", "mage", "fire", n1_10="yes", n2_20="yes"),
                row(2, "dps", "mage", "fire", n1_10="yes"),
            ]
            with tempfile.TemporaryDirectory() as tmp:
                store = ProfileStore(Path(tmp) / "profiles.json")
                history = [row(3, "dps", "mage", "fire", n1_10="yes")]
                store.observe(rows + history, "raid-helper", c["nights"], c["raids"])
                for uid, t in signup_targets(rows + history, "raid-helper", c):
                    store.link_wcl("raid-helper", uid, t, int(uid) + 120)
                app = SimpleNamespace(
                    root=root, profile_store=store, update_calculate_button=lambda: None
                )
                with mock.patch("raid_wcl_ui.load_local_credentials", return_value=("", "", "")):
                    d = WCLDialog(app, dict(profile_source="raid-helper", planning_rows=rows), c)
                root.update()
                self.assertEqual(set(d.tree.get_children()), {"p:1", "p:2", "p:3"})
                self.assertEqual(len(d.tree["columns"]), 6)
                self.assertFalse(hasattr(d, "include_profiles"))
                self.assertEqual({uid for uid, _ in d.week_targets}, {"1", "2"})
                self.assertEqual(
                    len(d.targets), len({(uid, target_key(t)) for uid, t in d.targets})
                )
                self.assertIn("Profile only", d.tree.item("p:3", "values")[-1])
                # The historical profile is visible but does not modify real signup targets.
                self.assertEqual(d.week_targets, signup_targets(rows, "raid-helper", c))
                d.tree.selection_set("p:1")
                selected = d.selections()
                self.assertEqual(len(selected), 3)
                d.sort_by("10:med_best")
                self.assertEqual(d.selections(), selected)
                # Double-click opens the actual profile for the clicked identity, not
                # the detail table or the first of several selected players.
                from player_profiles_ui import ProfilesDialog

                opened = []

                def open_profile(*args, **kwargs):
                    dialog = ProfilesDialog(*args, **kwargs)
                    opened.append(dialog)
                    return dialog

                d.tree.selection_set("p:1", "p:2")
                d.tree.see("p:2")
                root.update()
                _, y, _, h = d.tree.bbox("p:2")
                with mock.patch("player_profiles_ui.ProfilesDialog", side_effect=open_profile):
                    self.assertEqual(d.open_player_profile(SimpleNamespace(y=y + h // 2)), "break")
                profile = opened[0]
                root.update()
                self.assertEqual(profile.key, ("raid-helper", "2"))
                self.assertEqual(profile.items[profile.tree.selection()[0]], ("raid-helper", "2"))
                self.assertEqual(profile.window.grab_current(), profile.window)
                self.assertIn("122", profile.parses.get("1.0", "end"))
                self.assertFalse(d.detailed_view)
                self.assertEqual(set(d.tree.get_children()), {"p:1", "p:2", "p:3"})
                profile.notes.insert("1.0", "Test from WCL")
                profile.save()
                profile.close()
                root.update()
                self.assertEqual(store.data["raid-helper"]["2"]["notes"], "Test from WCL")
                self.assertEqual(d.window.grab_current(), d.window)
                self.assertFalse(d.detailed_view)
                self.assertEqual(set(d.tree.get_children()), {"p:1", "p:2", "p:3"})
                d.tree.selection_set("p:1")
                d.toggle_view()
                self.assertEqual(set(d.tree.get_children()), {str(i) for i in selected})
                self.assertEqual(d.selections(), selected)
                self.assertEqual(d.detail_uids, {"1"})
                # A re-render and a sort cannot expose the other player's records.
                d.render()
                d.sort_by("raid")
                self.assertEqual(set(d.tree.get_children()), {str(i) for i in selected})
                self.assertIn("raid", d.tree["columns"])
                d.tree.selection_set(str(selected[0]))
                with mock.patch("raid_wcl_ui.messagebox.askyesno", return_value=True):
                    d.unlink()
                uid, target = d.targets[selected[0]]
                self.assertIsNone(store.wcl_record("raid-helper", uid, target))
                uid, target = d.targets[selected[1]]
                self.assertIsNotNone(store.wcl_record("raid-helper", uid, target))
                d.toggle_view()
                self.assertEqual(d.tree.selection(), ("p:1",))
                # Conflict between same-class linked IDs must require detail review.
                uid, target = d.targets[selected[0]]
                store.link_wcl("raid-helper", uid, target, 999)
                d.render()
                with (
                    mock.patch("raid_wcl_ui.messagebox.showinfo") as warning,
                    mock.patch("raid_wcl_ui.simpledialog.askstring") as ask,
                ):
                    d.link()
                    warning.assert_called_once()
                    ask.assert_not_called()
                self.assertTrue(d.detailed_view)
                self.assertEqual(d.selections(), [])
                self.assertEqual(set(d.tree.get_children()), {str(i) for i in selected})
                # Back retains the player focus even with no detail rows selected.
                d.toggle_view()
                self.assertEqual(d.tree.selection(), ("p:1",))
                self.assertEqual(set(d.tree.get_children()), {"p:1", "p:2", "p:3"})
                # The details button respects the selected player too.
                d.tree.selection_set("p:2")
                d.toggle_view()
                self.assertEqual(d.detail_uids, {"2"})
                self.assertEqual(len(d.tree.get_children()), 3)
                # Check the table and actions at the minimum size after scrolling.
                d.toggle_view()
                x, y = d.window.minsize()
                d.window.geometry(f"{x}x{y}+0+0")
                root.update()
                d.body.viewport.yview_moveto(1)
                root.update()
                self.assertGreater(d.tree.winfo_height(), 30)
                for label in (
                    "Link selected…",
                    "Refresh selected",
                    "Refresh all linked",
                ):
                    buttons = [
                        w
                        for w in d.close_btn.master.winfo_children()
                        if isinstance(w, ttk.Button) and w.cget("text") == label
                    ]
                    self.assertEqual(len(buttons), 1)
                    b = buttons[0]
                    self.assertTrue(b.winfo_ismapped())
                    self.assertLessEqual(
                        b.winfo_rooty() + b.winfo_height(),
                        d.window.winfo_rooty() + d.window.winfo_height(),
                    )
                d.close()
                with mock.patch("raid_wcl_ui.load_local_credentials", return_value=("", "", "")):
                    saved = WCLDialog(
                        app,
                        dict(profile_source="raid-helper", planning_rows=[]),
                        c,
                        saved_only=True,
                    )
                    self.assertEqual(set(saved.tree.get_children()), {"p:1", "p:2", "p:3"})
                    self.assertEqual(saved.week_targets, [])
                    root.update_idletasks()
                    saved.close()
                    c["warcraft_logs"]["profile_import_enabled"] = False
                    legacy = WCLDialog(
                        app, dict(profile_source="raid-helper", planning_rows=rows), c
                    )
                    self.assertEqual(set(legacy.tree.get_children()), {"p:1", "p:2"})
                    self.assertEqual(legacy.targets, legacy.week_targets)
                    root.update_idletasks()
                    legacy.close()
                self.assertEqual(callback_errors, [])
        finally:
            root.destroy()

    def test_lookup_error_report_collects_all_affected_rows(self):
        from raid_wcl_ui import WCLDialog

        d = WCLDialog.__new__(WCLDialog)
        d.targets = [
            ("1", self.target()),
            ("2", dict(self.target(raid="20"), signup_name="Other")),
        ]
        d.errors = {0: "WCL rejected the ranking query: Invalid spec", 1: "Timeout"}
        d.store = mock.Mock()
        d.store.wcl_record.side_effect = [
            {"character_id": 123, "score": {"character_name": "Real Name"}},
            {"character_id": 456, "score": None},
        ]
        d.source = "raid-helper"
        report = d.error_report()
        for expected in (
            "Alias",
            "Real Name",
            "ID 123",
            "Barrow Deeps",
            "Invalid spec",
            "Other",
            "ID 456",
            "Hyjal Summit",
            "Timeout",
        ):
            self.assertIn(expected, report)

    def test_oauth_and_zone_query(self):
        from raid_wcl import API_URL, TOKEN_URL

        client, transport = self.client(self.payload())
        result = client.fetch(123, self.target())
        self.assertEqual(result["median"], 72.3)
        self.assertEqual(result["best"], 94.5)
        self.assertEqual(result["zone_id"], 3003)
        self.assertEqual(result["size"], 10)
        first, second = transport.call_args_list
        self.assertEqual(first.args[0], TOKEN_URL)
        self.assertEqual(first.args[2]["Authorization"], "Basic aWQ6c2VjcmV0")
        self.assertEqual(second.args[0], API_URL)
        self.assertEqual(second.args[2]["Authorization"], "Bearer test-token")
        self.assertEqual(
            json.loads(second.args[1])["variables"],
            dict(id=123, zone=3003, size=10, spec="Fire", role="DPS"),
        )
        self.assertIn("metric: dps", json.loads(second.args[1])["query"])
        client, transport = self.client(self.payload(cls=9))
        result = client.fetch(123, self.target("healer", "shaman", "restoration", "20"))
        self.assertEqual(
            json.loads(transport.call_args.args[1])["variables"],
            dict(id=123, zone=3002, size=20, spec="Restoration", role="Healer"),
        )
        self.assertIn("metric: hps", json.loads(transport.call_args.args[1])["query"])
        self.assertEqual(result["metric"], "hps")

    def test_load_signups_without_solver_or_recruits(self):
        from raid_gui_worker import load_wcl_signups
        from raid_wcl import signup_targets

        c = config()
        c["parse_night"] = {"enabled": True}
        r = row(1, "dps", "mage", "fire", n1_10="yes")
        with tempfile.TemporaryDirectory() as tmp:
            week = snapshot([r])
            req = dict(
                snapshot=week,
                config=c,
                recruits=[{"invalid": "ignored"}],
            )
            with mock.patch("raid_builder.solve", side_effect=AssertionError("No solver expected")):
                data = load_wcl_signups(req)
            self.assertEqual(data["profile_source"], "raid-helper")
            store = ProfileStore(Path(tmp) / "profiles.json")
            store.observe(data["planning_rows"], "raid-helper", c["nights"], c["raids"])
            [(uid, target)] = signup_targets(data["planning_rows"], "raid-helper", c)
            store.link_wcl("raid-helper", uid, target, 123)
            self.assertEqual(store.wcl_record("raid-helper", uid, target)["character_id"], 123)

    def test_report_import_uses_shared_api_and_ranked_character_ids(self):
        from raid_wcl import API_URL, WCLError, report_code

        code = "AbCdEfGh12345678"
        url = f"https://forever.warcraftlogs.com/reports/{code}#fight=3"
        self.assertEqual(report_code(url), code)
        self.assertEqual(report_code(code), code)
        for bad in (
            "https://www.warcraftlogs.com/reports/" + code,
            "https://evil.test/reports/" + code,
            "https://forever.warcraftlogs.com.evil/reports/" + code,
            "http://forever.warcraftlogs.com/reports/" + code,
            "abc",
        ):
            with self.assertRaises(ValueError):
                report_code(bad)
        chars = [
            dict(id=123, name="Ozzy Blinks", classID=4),
            dict(id=456, name="Heals", classID=9),
            None,
        ]
        report = dict(
            code=code,
            title="Raid",
            zone=dict(id=3003, name="Barrow Deeps"),
            rankedCharacters=chars + [chars[0]],
        )
        client, transport = self.client({"data": {"reportData": {"report": report}}})
        data = client.report_characters(url)
        self.assertEqual(
            data["characters"],
            [
                dict(id=456, name="Heals", **{"class": "shaman"}),
                dict(id=123, name="Ozzy Blinks", **{"class": "mage"}),
            ],
        )
        self.assertEqual(transport.call_args.args[0], API_URL)
        sent = json.loads(transport.call_args.args[1])
        self.assertEqual(sent["variables"], dict(code=code))
        self.assertIn("rankedCharacters { id name classID }", sent["query"])
        client, _ = self.client(
            {
                "data": {
                    "reportData": {"report": dict(report, zone=dict(id=3001, name="Onyxia's Lair"))}
                }
            }
        )
        self.assertEqual(len(client.report_characters(code)["characters"]), 2)
        for bad in (
            None,
            dict(report, zone={"id": 33}),
            dict(report, code="unrelated"),
            dict(report, rankedCharacters=[]),
            dict(report, rankedCharacters=[dict(id=0, name="X", classID=4)]),
            dict(report, rankedCharacters=chars + [dict(id=123, name="Wrong", classID=4)]),
        ):
            client, _ = self.client({"data": {"reportData": {"report": bad}}})
            with self.assertRaises(WCLError):
                client.report_characters(code)
        client, _ = self.client({"errors": [{"message": "bad report"}]})
        with self.assertRaises(WCLError):
            client.report_characters(code)

    def test_actual_wcl_class_ids_report_matches_ozzy_across_raid_types(self):
        from raid_wcl import CLASS_IDS, suggest_report_matches

        expected = dict(
            druid=2,
            hunter=3,
            mage=4,
            paladin=6,
            priest=7,
            rogue=8,
            shaman=9,
            warlock=10,
            warrior=11,
        )
        self.assertEqual(CLASS_IDS, expected)
        code = "AbCdEfGh12345678"
        chars = [
            dict(
                id=i + 100,
                name="Ozzy Blinks" if cls == "mage" else cls.title(),
                classID=ident,
            )
            for i, (cls, ident) in enumerate(expected.items())
        ]
        payload = {
            "data": {
                "reportData": {
                    "report": dict(
                        code=code,
                        title="Hyjal",
                        zone=dict(id=3002, name="Hyjal Summit"),
                        rankedCharacters=chars,
                    )
                },
                "gameData": {"classes": [dict(slug=k.title(), id=v) for k, v in expected.items()]},
            }
        }
        client, transport = self.client(payload)
        result = client.report_characters(code)
        self.assertEqual({c["class"] for c in result["characters"]}, set(expected))
        mage = next(c for c in result["characters"] if c["name"] == "Ozzy Blinks")
        self.assertEqual(mage["class"], "mage")
        t = dict(self.target(), signup_name="Ozzy")
        self.assertEqual(
            suggest_report_matches(
                [("1", t), ("1", dict(t, raid_type="20"))], result["characters"], {}
            ),
            {0: (mage["id"], "Partial name"), 1: (mage["id"], "Partial name")},
        )
        self.assertIn(
            "gameData { classes { id slug } }",
            json.loads(transport.call_args.args[1])["query"],
        )
        self.assertTrue(client._class_metadata_read)

    def test_wcl_metadata_mapping_overrides_fallback_and_verified_class(self):
        from raid_wcl import CLASS_IDS, WCLClient, WCLError

        mapping = {k: v + 100 for k, v in CLASS_IDS.items()}
        payload = self.payload(cls=mapping["mage"])
        payload["data"]["gameData"] = {"classes": [dict(slug=k, id=v) for k, v in mapping.items()]}
        transport = mock.Mock(
            side_effect=[
                {"access_token": "test-token"},
                payload,
                self.payload(cls=mapping["mage"]),
            ]
        )
        client = WCLClient("id", "secret", transport)
        self.assertEqual(client.fetch(123, self.target())["verified_class"], "mage")
        self.assertEqual(client.fetch(123, self.target(raid="20"))["zone_id"], 3002)
        self.assertNotIn("gameData", json.loads(transport.call_args.args[1])["query"])
        bad = self.payload(cls=4)
        bad["data"]["gameData"] = {"classes": [dict(slug="mage", id=4)]}
        client, _ = self.client(bad)
        with self.assertRaisesRegex(WCLError, "class metadata"):
            client.fetch(123, self.target())

    def test_legacy_wrong_class_scores_are_invalidated_without_erasing_links(self):
        c = config()
        t = self.target()
        t["signup_name"] = "P1"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.json"
            store = ProfileStore(path)
            store.observe(
                [row(1, "dps", "mage", "fire", n1_10="yes")],
                "raid-helper",
                c["nights"],
                c["raids"],
            )
            store.link_wcl("raid-helper", "1", t, 123)
            client, _ = self.client(self.payload())
            score = client.fetch(123, t)
            score.pop("verified_class")
            store.save_wcl_score("raid-helper", "1", t, 123, score)
            reopened = ProfileStore(path)
            record = reopened.wcl_record("raid-helper", "1", t)
            self.assertEqual(record["character_id"], 123)
            self.assertIsNone(record["score"])
            client, _ = self.client(self.payload())
            reopened.save_wcl_score("raid-helper", "1", t, 123, client.fetch(123, t))
            self.assertEqual(
                ProfileStore(path).wcl_record("raid-helper", "1", t)["score"]["verified_class"],
                "mage",
            )

    def test_report_suggestions_only_exact_unambiguous_unlinked(self):
        from raid_wcl import suggest_report_matches

        t = self.target()
        t["signup_name"] = "Ozzy Blinks"
        h = self.target("healer", "shaman", "restoration")
        h["signup_name"] = "Heals"
        targets = [
            ("1", t),
            ("1", dict(t, raid_type="20")),
            ("2", h),
            ("3", dict(h, signup_name="Alias")),
            ("4", dict(t, signup_name="same")),
            ("5", dict(t, signup_name="same")),
            ("6", dict(t, signup_name="ambiguous")),
            ("7", dict(t, signup_name="Wrong class")),
        ]
        chars = [
            dict(id=123, name="ozzy blinks", **{"class": "mage"}),
            dict(id=456, name="Heals", **{"class": "shaman"}),
            dict(id=700, name="same", **{"class": "mage"}),
            dict(id=800, name="ambiguous", **{"class": "mage"}),
            dict(id=801, name="ambiguous", **{"class": "mage"}),
            dict(id=900, name="Wrong class", **{"class": "warrior"}),
        ]
        self.assertEqual(
            {k: v[0] for k, v in suggest_report_matches(targets, chars, {}).items()},
            {0: 123, 1: 123, 2: 456},
        )
        cache = {
            "2": [dict(target=h, character_id=12, score=None)],
            "9": [dict(target=t, character_id=123, score=None)],
        }
        self.assertEqual(
            {k: v[0] for k, v in suggest_report_matches(targets, chars, cache).items()}, {}
        )

    def test_report_suggestions_normalize_partial_fuzzy_and_history(self):
        from raid_wcl import suggest_report_matches

        def target(name, raid="10", cls="mage"):
            return dict(self.target(raid=raid, cls=cls), signup_name=name)

        targets = [
            ("1", target("Ozzy")),
            ("1", target("Ozzy", "20")),
            ("2", target("Alex | MoVaughn")),
            ("3", target("Café Raid")),
            ("4", target("Uni")),
            ("5", target("Stabbyofdoom")),
            ("6", target("Guild Label")),
            ("7", target("Alt Signup")),
            ("7", target("Alt Signup", "20")),
            ("8", target("Unrelated")),
        ]
        chars = [
            dict(id=i, name=n, **{"class": "mage"})
            for i, n in [
                (101, "Ozzy Blinks"),
                (102, "MoVaughn"),
                (103, "CafeRaid"),
                (104, "Uni Arcane"),
                (105, "Stabbyofdom"),
                (106, "Lucidity"),
                (107, "Completely Different"),
                (108, "Other"),
            ]
        ]
        profiles = {"6": {"aliases": ["Lucidity"], "label": ""}}
        cache = {"7": [dict(target=targets[7][1], character_id=107, score=None)]}
        matches = suggest_report_matches(targets, chars, cache, profiles)
        self.assertEqual(
            {i: ident for i, (ident, _) in matches.items()},
            {0: 101, 1: 101, 2: 102, 3: 103, 4: 104, 5: 105, 6: 106, 8: 107},
        )
        self.assertEqual(matches[8][1], "Previously linked")
        self.assertEqual(matches[6][1], "Profile alias")
        self.assertNotIn(7, matches)

    def test_report_suggestions_do_not_force_ambiguous_or_reuse_alt(self):
        from raid_wcl import suggest_report_matches

        def t(name):
            return dict(self.target(), signup_name=name)

        chars = [
            dict(id=1, name="Ozzy Blinks", **{"class": "mage"}),
            dict(id=2, name="Ozzy Frost", **{"class": "mage"}),
        ]
        self.assertEqual(suggest_report_matches([("1", t("Ozzy"))], chars, {}), {})
        self.assertEqual(
            suggest_report_matches([("1", t("Ozzy")), ("2", t("Ozzy"))], chars[:1], {}),
            {},
        )
        # Exact evidence wins over a weaker partial match; a same-class alt
        # with another signed name cannot get the same character by default.
        matches = suggest_report_matches([("1", t("Ozzy Blinks")), ("1", t("Ozzy"))], chars[:1], {})
        self.assertEqual(matches, {0: (1, "Exact name")})
        cache = {"2": [dict(target=t("Ozzy Blinks"), character_id=1, score=None)]}
        self.assertEqual(suggest_report_matches([("1", t("Ozzy Blinks"))], chars[:1], cache), {})

    def test_class_only_suggestion_is_opt_in_and_unique(self):
        from raid_wcl import suggest_class_only_matches, suggest_report_matches

        t = self.target()
        t["signup_name"] = "DiscordAlias"
        chars = [dict(id=123, name="Different Name", **{"class": "mage"})]
        targets = [("1", t), ("1", dict(t, raid_type="20"))]
        self.assertEqual(suggest_report_matches(targets, chars, {}), {})
        self.assertEqual(
            suggest_class_only_matches(targets, chars, {}, {}),
            {0: (123, "Class only — verify"), 1: (123, "Class only — verify")},
        )
        self.assertEqual(suggest_class_only_matches(targets + [("2", t)], chars, {}, {}), {})
        self.assertEqual(
            suggest_class_only_matches(
                targets, chars, {"2": [dict(target=t, character_id=123)]}, {}
            ),
            {},
        )

    def test_report_batch_atomic_save_preserves_scores_and_rejects_duplicate_owner(
        self,
    ):
        c = config()
        t = self.target()
        t["signup_name"] = "P1"
        t2 = dict(t, raid_type="20")
        h = dict(t, signup_name="P2")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.json"
            store = ProfileStore(path)
            store.observe(
                [
                    row(1, "dps", "mage", "fire", n1_10="yes", n2_20="yes"),
                    row(2, "dps", "mage", "fire", n1_10="yes"),
                ],
                "raid-helper",
                c["nights"],
                c["raids"],
            )
            store.link_wcl("raid-helper", "1", t, 123)
            client, _ = self.client(self.payload())
            store.save_wcl_score("raid-helper", "1", t, 123, client.fetch(123, t))
            old = store.wcl_record("raid-helper", "1", t)
            self.assertEqual(
                store.link_wcl_batch("raid-helper", [("1", t, 123), ("1", t2, 123), ("2", h, 456)]),
                2,
            )
            self.assertEqual(store.wcl_record("raid-helper", "1", t), old)
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                store.link_wcl_batch("raid-helper", [("1", t2, 999), ("2", h, 123)])
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(store.wcl_record("raid-helper", "1", t2)["character_id"], 123)
            with mock.patch.object(store, "save", side_effect=OSError("disk error")):
                with self.assertRaises(OSError):
                    store.link_wcl_batch("raid-helper", [("1", t, 222)])
            self.assertEqual(store.wcl_record("raid-helper", "1", t), old)
            self.assertEqual(store.link_wcl_batch("raid-helper", [("1", t, 222)]), 1)
            self.assertIsNone(store.wcl_record("raid-helper", "1", t)["score"])
            self.assertEqual(
                ProfileStore(path).wcl_record("raid-helper", "2", h)["character_id"], 456
            )

    def test_saved_profiles_candidates_without_weekly_signups(self):
        import raid_parse
        from raid_wcl import profile_targets, suggest_report_matches

        c = config()
        with tempfile.TemporaryDirectory() as tmp:
            store = ProfileStore(Path(tmp) / "profiles.json")
            historical = dict(row(1, "dps", "mage", "fire", n1_10="yes"), profile_id_stable="yes")
            store.observe([historical], "raid-helper", c["nights"], c["raids"])
            targets = profile_targets(store.data["raid-helper"], c)
            self.assertEqual({t["raid_type"] for _, t in targets}, {"10", "20", "40"})
            self.assertEqual({uid for uid, _ in targets}, {"1"})
            matches = suggest_report_matches(
                targets, [dict(id=123, name="P1", **{"class": "mage"})], {}
            )
            self.assertEqual(
                {i: ident for i, (ident, _) in matches.items()}, dict.fromkeys(range(3), 123)
            )
            store.link_wcl_batch(
                "raid-helper",
                [(*targets[i], ident) for i, (ident, _) in matches.items()],
            )
            self.assertEqual(
                raid_parse.restrict_records([], "raid-helper", c, store.wcl_cache("raid-helper")),
                {},
            )
            future = dict(row(1, "dps", "mage", "fire", n2_20="yes"), profile_id_stable="yes")
            records = raid_parse.restrict_records(
                [future], "raid-helper", c, store.wcl_cache("raid-helper")
            )
            self.assertEqual([r["target"]["raid_type"] for r in records["1"]], ["20"])

    def test_pending_report_persists_and_matches_later(self):
        from raid_wcl import signup_targets, suggest_report_matches

        c = config()
        char = dict(id=456, name="P2", **{"class": "mage"})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.json"
            store = ProfileStore(path)
            self.assertEqual(store.link_wcl_batch("raid-helper", [], report_characters=[char]), 0)
            store = ProfileStore(path)
            self.assertEqual(store.data["raid-helper"], {})
            self.assertEqual(store.pending_wcl_characters("raid-helper"), [char])
            # Report import does not create a profile or infer availability.
            rows = [dict(row(2, "dps", "mage", "fire", n1_20="yes"), profile_id_stable="yes")]
            store.observe(rows, "raid-helper", c["nights"], c["raids"])
            targets = signup_targets(rows, "raid-helper", c)
            matches = suggest_report_matches(
                targets, store.pending_wcl_characters("raid-helper"), {}
            )
            self.assertEqual(matches[0][0], 456)
            store.link_wcl_batch("raid-helper", [(*targets[0], 456)], report_characters=[char])
            self.assertEqual(ProfileStore(path).pending_wcl_characters("raid-helper"), [])
            self.assertEqual(
                ProfileStore(path).wcl_record("raid-helper", *targets[0])["character_id"],
                456,
            )

    def test_pending_and_links_save_atomically_and_rollback(self):
        c = config()
        t = dict(self.target(), signup_name="P1")
        char = dict(id=456, name="Unmatched", **{"class": "mage"})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.json"
            store = ProfileStore(path)
            store.observe(
                [
                    dict(
                        row(1, "dps", "mage", "fire", n1_10="yes"),
                        profile_id_stable="yes",
                    )
                ],
                "raid-helper",
                c["nights"],
                c["raids"],
            )
            before = path.read_bytes()
            with mock.patch.object(store, "save", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    store.link_wcl_batch("raid-helper", [("1", t, 123)], report_characters=[char])
            self.assertEqual(path.read_bytes(), before)
            self.assertIsNone(store.wcl_record("raid-helper", "1", t))
            self.assertEqual(store.pending_wcl_characters("raid-helper"), [])
            store.link_wcl_batch("raid-helper", [("1", t, 123)], report_characters=[char])
            store.link_wcl_batch("raid-helper", [("1", dict(t, raid_type="20"), 123)])
            self.assertEqual(ProfileStore(path).pending_wcl_characters("raid-helper"), [char])

    def test_open_wcl_without_signups_uses_profile_mode(self):
        from raid_gui import RaidApp

        app = mock.Mock()
        app.running = False
        app.wcl_week_signups = None
        app.wcl_signup_request.return_value = dict(
            operation="load_wcl_signups",
            events=[],
            config=config(),
        )
        with mock.patch("raid_wcl_ui.WCLDialog") as dialog:
            RaidApp.open_wcl(app)
            dialog.assert_called_once_with(
                app,
                dict(profile_source="raid-helper", planning_rows=[]),
                app.wcl_signup_request.return_value["config"],
                saved_only=True,
            )
        app.launch_worker.assert_not_called()
        self.assertIsNone(app.wcl_week_signups)

    def test_import_empty_targets_allowed_and_legacy_gate_preserved(self):
        from raid_wcl_ui import WCLDialog

        d = WCLDialog.__new__(WCLDialog)
        d.running = False
        d.targets = []
        d.window = mock.Mock()
        d.profile_import_enabled = False
        with (
            mock.patch("raid_wcl_ui.messagebox.showinfo") as blocked,
            mock.patch("raid_wcl_ui.simpledialog.askstring", return_value=None) as ask,
        ):
            d.import_report()
            blocked.assert_called_once()
            ask.assert_not_called()
            d.profile_import_enabled = True
            d.import_report()
            ask.assert_called_once()

    def test_review_can_save_unmatched_report_without_profiles(self):
        from raid_wcl_ui import ReportImportDialog

        d = ReportImportDialog.__new__(ReportImportDialog)
        d.profile_import_enabled = True
        d.targets = []
        d.proposals = {}
        d.existing = {}
        d.cache = {}
        d.characters = {123: dict(id=123, name="Unknown", **{"class": "mage"})}
        d.parent = mock.Mock()
        d.parent.store.link_wcl_batch.return_value = 0
        d.parent.store.pending_wcl_characters.return_value = list(d.characters.values())
        d.window = mock.Mock()
        with mock.patch("raid_wcl_ui.messagebox.askyesno", return_value=False):
            d.apply()
        d.parent.store.link_wcl_batch.assert_not_called()
        with mock.patch("raid_wcl_ui.messagebox.askyesno", return_value=True):
            d.apply()
        d.parent.store.link_wcl_batch.assert_called_once_with(
            d.parent.source, [], report_characters=list(d.characters.values())
        )

    def test_report_dialog_fetches_and_opens_review_without_saving(self):
        from raid_wcl_ui import WCLDialog

        d = WCLDialog.__new__(WCLDialog)
        d.running = False
        d.buttons = []
        d.close_btn = mock.Mock()
        d.progress = mock.Mock()
        d.body = mock.Mock()
        d.status = mock.Mock()
        d.window = mock.Mock()
        d.store = mock.Mock()
        d.client_id = mock.Mock()
        d.secret = mock.Mock()
        d.targets = [("1", self.target())]
        report = dict(characters=[dict(id=123, name="Alias", **{"class": "mage"})])
        with (
            mock.patch("raid_wcl_ui.simpledialog.askstring", return_value="AbCdEfGh12345678"),
            mock.patch("raid_wcl_ui.WCLClient") as client,
            mock.patch("raid_wcl_ui.threading.Thread") as thread,
            mock.patch("raid_wcl_ui.ReportImportDialog") as review,
        ):
            client.return_value.report_characters.return_value = report
            thread.side_effect = lambda **kw: mock.Mock(start=kw["target"])
            d.import_report()
            d.poll_report()
            review.assert_called_once_with(d, report)
            client.return_value.report_characters.assert_called_once_with("AbCdEfGh12345678")
        self.assertFalse(d.running)
        d.store.link_wcl_batch.assert_not_called()

    def grouped_review(self):
        from raid_wcl import report_target_groups, suggest_report_matches
        from raid_wcl_ui import ReportImportDialog

        d = ReportImportDialog.__new__(ReportImportDialog)
        d.targets = [
            ("1", self.target()),
            ("1", self.target(raid="20", spec="frost")),
            ("1", self.target(cls="priest", spec="shadow")),
            ("1", dict(self.target(), signup_name="Other Mage")),
            ("2", self.target()),
        ]
        d.groups = {indices[0]: indices for indices in report_target_groups(d.targets).values()}
        d.characters = {
            123: dict(id=123, name="Alias", **{"class": "mage"}),
            456: dict(id=456, name="Alias Priest", **{"class": "priest"}),
            789: dict(id=789, name="Other Mage", **{"class": "mage"}),
        }
        d.cache = {}
        d.existing = dict.fromkeys(range(len(d.targets)))
        d.profiles = {}
        matches = suggest_report_matches(d.targets, list(d.characters.values()), d.cache)
        d.proposals = {i: ident for i, (ident, _) in matches.items()}
        d.reasons = {i: reason for i, (_, reason) in matches.items()}
        d.tree = mock.Mock()
        d.tree.selection.return_value = ()
        d.tree.get_children.return_value = ()
        d.choice = mock.Mock()
        d.assign_button = mock.Mock()
        d.apply_button = mock.Mock()
        d.status = mock.Mock()
        d.window = mock.Mock()
        d.parent = mock.Mock()
        d.parent.errors = {}
        return d

    def test_review_groups_same_character_across_raids_not_alts(self):
        d = self.grouped_review()
        self.assertEqual(d.groups, {0: [0, 1], 2: [2], 3: [3], 4: [4]})
        d.proposals.update({0: 123, 1: 123})
        d.reasons.update({0: "Manual match", 1: "Manual match"})
        d.render()
        rows = [call.kwargs for call in d.tree.insert.call_args_list]
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["values"][2], "Mage / Fire, Frost")
        self.assertEqual(rows[0]["values"][3], "Barrow Deeps, Hyjal Summit")
        self.assertEqual(rows[0]["values"][5], "Alias (123)")
        self.assertEqual(rows[1]["values"][2], "Priest / Shadow")

    def test_review_assign_and_clear_applies_to_group(self):
        d = self.grouped_review()
        d.proposals.clear()
        d.reasons.clear()
        d.tree.selection.return_value = ("0",)
        self.assertEqual(d.indices(), [0, 1])
        d.selection_changed()
        d.choice.current.return_value = d.options.index(123)
        d.assign()
        self.assertEqual(d.proposals, {0: 123, 1: 123})
        d.parent.store.link_wcl_batch.return_value = 2
        with mock.patch("raid_wcl_ui.messagebox.askyesno", return_value=True):
            d.apply()
        d.parent.store.link_wcl_batch.assert_called_once_with(
            d.parent.source, [("1", d.targets[0][1], 123), ("1", d.targets[1][1], 123)]
        )
        d.clear()
        self.assertEqual(d.proposals, {})
        # Selecting different characters must not accidentally link both to one ID.
        d.tree.selection.return_value = ("0", "3")
        d.selection_changed()
        self.assertEqual(d.options, [])
        d.assign()
        self.assertEqual(d.proposals, {})

    def test_review_shows_saved_conflict_and_replaces_only_changed_link(self):
        d = self.grouped_review()
        d.proposals.clear()
        d.reasons.clear()
        d.existing.update({0: {"character_id": 123}, 1: {"character_id": 789}})
        d.render()
        row = d.tree.insert.call_args_list[0].kwargs
        self.assertEqual(row["values"][4], "123, 789")
        self.assertIn("Conflicting saved IDs", row["values"][-1])
        self.assertEqual(row["tags"], ("conflict",))
        self.assertIn("1 saved-link conflicts", d.status.set.call_args.args[0])
        d.tree.selection.return_value = ("0",)
        d.selection_changed()
        d.choice.current.return_value = d.options.index(123)
        d.assign()
        self.assertEqual(d.proposals, {0: 123, 1: 123})
        self.assertIn(
            "Resolve conflicting IDs on save",
            d.tree.insert.call_args_list[4].kwargs["values"][-1],
        )
        d.parent.store.link_wcl_batch.return_value = 1
        with mock.patch("raid_wcl_ui.messagebox.askyesno", return_value=True):
            d.apply()
        d.parent.store.link_wcl_batch.assert_called_once_with(
            d.parent.source, [("1", d.targets[1][1], 123)]
        )

    def test_review_requires_confirmation_and_saves_only_proposed_changes(self):
        from raid_wcl_ui import ReportImportDialog

        d = ReportImportDialog.__new__(ReportImportDialog)
        d.window = mock.Mock()
        d.parent = mock.Mock()
        d.parent.errors = {0: "old", 1: "keep"}
        d.targets = [("1", self.target()), ("2", self.target()), ("3", self.target())]
        d.proposals = {0: 123, 1: 456}
        d.existing = {0: None, 1: {"character_id": 456}, 2: {"character_id": 789}}
        with mock.patch("raid_wcl_ui.messagebox.askyesno", return_value=False):
            d.apply()
        d.parent.store.link_wcl_batch.assert_not_called()
        d.window.destroy.assert_not_called()
        d.parent.store.link_wcl_batch.return_value = 1
        with mock.patch("raid_wcl_ui.messagebox.askyesno", return_value=True):
            d.apply()
        d.parent.store.link_wcl_batch.assert_called_once_with(
            d.parent.source, [("1", self.target(), 123)]
        )
        self.assertEqual(d.parent.errors, {1: "keep"})
        d.window.destroy.assert_called_once()

    def test_forever_uses_documented_shared_api_and_distinguishes_404(self):
        from urllib.error import HTTPError

        from raid_wcl import API_URL, TOKEN_URL, WCLError, request_json

        self.assertEqual(API_URL, "https://www.warcraftlogs.com/api/v2/client")
        self.assertEqual(TOKEN_URL, "https://www.warcraftlogs.com/oauth/token")
        for url, stage in (
            (API_URL, "public GraphQL request"),
            (TOKEN_URL, "OAuth token request"),
        ):
            with (
                self.subTest(stage=stage),
                mock.patch("raid_wcl.build_opener") as opener,
            ):
                opener.return_value.open.side_effect = HTTPError(url, 404, "Not Found", {}, None)
                with self.assertRaises(WCLError) as err:
                    request_json(url, b"{}", {})
                self.assertTrue(err.exception.stop)
                self.assertIn(stage, str(err.exception))
                self.assertIn(url, str(err.exception))

    def test_request_timeout(self):
        from raid_wcl import REQUEST_TIMEOUT_SECONDS, WCLError, request_json

        with mock.patch("raid_wcl.build_opener") as opener:
            opener.return_value.open.side_effect = TimeoutError()
            with self.assertRaisesRegex(WCLError, "timed out"):
                request_json("https://www.warcraftlogs.com/api/v2/client", b"{}", {})
            self.assertEqual(
                opener.return_value.open.call_args.kwargs["timeout"],
                REQUEST_TIMEOUT_SECONDS,
            )

    def test_lookup_watchdog_stop_and_late_response_isolation(self):
        from raid_wcl_ui import LOOKUP_WATCHDOG_SECONDS, WCLDialog

        dialog = WCLDialog.__new__(WCLDialog)
        dialog.buttons = [mock.Mock()]
        dialog.close_btn = mock.Mock()
        dialog.progress = mock.Mock()
        dialog.status = mock.Mock()
        dialog.body = mock.Mock()
        old_queue, old_stop = dialog.begin_lookup("Authenticating", 1)
        dialog.close()
        self.assertTrue(dialog.abort_if_stalled())
        self.assertFalse(dialog.running)
        self.assertTrue(old_stop.is_set())
        dialog.status.set.assert_called_with("Stopped. 0 saved; other scores unchanged.")
        new_queue, new_stop = dialog.begin_lookup("Fetching", 2)
        old_queue.put(("score", "late result"))
        self.assertTrue(new_queue.empty())
        self.assertFalse(new_stop.is_set())
        dialog.stage_started -= LOOKUP_WATCHDOG_SECONDS + 1
        self.assertTrue(dialog.abort_if_stalled())
        self.assertFalse(dialog.running)
        self.assertTrue(new_stop.is_set())
        self.assertIn("Timed out during Fetching", dialog.status.set.call_args.args[0])

    def test_named_link_dialog_reports_actual_region_and_finishes(self):
        from raid_wcl_ui import WCLDialog

        d = WCLDialog.__new__(WCLDialog)
        d.running = False
        d.buttons = []
        d.close_btn = mock.Mock()
        d.progress = mock.Mock()
        d.body = mock.Mock()
        d.status = mock.Mock()
        d.window = mock.Mock()
        d.client_id = mock.Mock()
        d.secret = mock.Mock()
        d.targets = [("1", self.target())]
        d.store = mock.Mock()
        d.store.wcl_cache.return_value = {"1": [{"character_id": 123, "score": None}]}
        d.source = "raid-helper"
        d.selections = mock.Mock(return_value=[0])
        d.confirm_link = mock.Mock()
        resolved = dict(id=123, name="Ozzy Blinks", region="US", server="normal")
        with (
            mock.patch(
                "raid_wcl_ui.simpledialog.askstring",
                return_value="https://forever.warcraftlogs.com/character/us/normal/ozzy%20blinks",
            ),
            mock.patch("raid_wcl_ui.WCLClient") as client,
            mock.patch("raid_wcl_ui.threading.Thread") as thread,
        ):
            client.return_value.resolve.return_value = resolved
            thread.side_effect = lambda **kw: mock.Mock(start=kw["target"])
            d.link()
        d.poll_link([0])
        self.assertFalse(d.running)
        d.confirm_link.assert_called_once_with([0], 123, "Ozzy Blinks (US / normal, ID 123)")

    def test_open_wcl_does_not_require_schedule(self):
        from raid_gui import RaidApp

        app = mock.Mock()
        app.running = False
        app.result = None
        app.last_successful_request = None
        app.wcl_week_signups = None
        req = dict(
            operation="load_wcl_signups",
            events=["123"],
            config=config(),
        )
        app.wcl_signup_request.return_value = req
        RaidApp.open_wcl(app)
        app.launch_worker.assert_called_once_with(req)

    def test_wcl_week_signups_reused_without_worker_or_profile_update(self):
        from raid_gui import RaidApp

        app = mock.Mock()
        app.running = False
        app.wcl_week_signups = None
        req = dict(
            operation="load_wcl_signups",
            events=["123"],
            config=config(),
        )
        data = dict(
            planning_rows=[row(1, "dps", "mage", "fire", n1_10="yes")],
            profile_source="raid_helper",
            summary=[],
            warnings=[],
        )
        app.wcl_signup_request.return_value = req
        with (
            mock.patch("raid_wcl_ui.WCLDialog") as dialog,
            mock.patch("raid_gui.messagebox.showinfo") as info,
        ):
            RaidApp.open_wcl(app)
            RaidApp.show_wcl_signups(app, data, req)
            RaidApp.open_wcl(app)
            app.wcl_signup_request.return_value = dict(req, events=["456"])
            RaidApp.open_wcl(app)
            app.launch_worker.assert_called_once_with(req)
            app.profile_store.observe.assert_called_once()
            self.assertEqual(dialog.call_count, 3)
            dialog.assert_called_with(app, data, req["config"])
            info.assert_called_once()
            self.assertIn("Reset raid week", info.call_args.args[1])
            self.assertEqual(app.wcl_week_signups, (data, req))

    def test_wcl_failed_or_discarded_load_can_retry(self):
        from raid_gui import RaidApp

        app = mock.Mock()
        app.running = False
        app.wcl_week_signups = None
        req = dict(
            operation="load_wcl_signups",
            events=["123"],
            config=config(),
        )
        data = dict(planning_rows=[], profile_source="raid_helper")
        app.wcl_signup_request.return_value = dict(req, events=["456"])
        RaidApp.show_wcl_signups(app, data, req)
        self.assertIsNone(app.wcl_week_signups)
        app.wcl_signup_request.return_value = req
        app.profile_store.observe.side_effect = OSError("write failed")
        with (
            mock.patch("raid_gui.messagebox.showerror"),
            mock.patch("raid_wcl_ui.WCLDialog") as dialog,
        ):
            RaidApp.show_wcl_signups(app, data, req)
            self.assertIsNone(app.wcl_week_signups)
            dialog.assert_not_called()
        RaidApp.open_wcl(app)
        app.launch_worker.assert_called_once_with(req)

    def test_no_logs_zero_and_bad_response_distinct(self):
        from raid_wcl import WCLError

        client, _ = self.client(
            self.payload(
                rankings={
                    "rankings": [{"totalKills": 0}],
                    "bestPerformanceAverage": 0,
                    "medianPerformanceAverage": 0,
                }
            )
        )
        score = client.fetch(123, self.target())
        self.assertEqual(score["status"], "no_logs")
        self.assertIsNone(score["median"])
        client, _ = self.client(
            self.payload(
                rankings={
                    "rankings": [{"totalKills": 1}],
                    "bestPerformanceAverage": 0,
                    "medianPerformanceAverage": 0,
                }
            )
        )
        self.assertEqual(client.fetch(123, self.target())["median"], 0)
        for payload in (
            self.payload(cls=7),
            self.payload(rankings={"rankings": [{"totalKills": 1}]}),
            self.payload(
                rankings={
                    "rankings": [{"totalKills": 1}],
                    "bestPerformanceAverage": 105,
                    "medianPerformanceAverage": 50,
                }
            ),
            {"errors": [{"message": "invalid"}]},
        ):
            client, _ = self.client(payload)
            with self.assertRaises(WCLError):
                client.fetch(123, self.target())

    def test_profile_cache_and_relink(self):
        c = config()
        t = self.target()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.json"
            store = ProfileStore(path)
            r = row(1, "dps", "mage", "fire", n1_10="yes")
            r["character"] = "Alias"
            store.observe([r], "raid-helper", c["nights"], c["raids"])
            self.assertIsNone(store.wcl_record("raid-helper", "1", t))
            store.link_wcl("raid-helper", "1", t, 123)
            client, _ = self.client(self.payload())
            score = client.fetch(123, t)
            store.save_wcl_score("raid-helper", "1", t, 123, score)
            store = ProfileStore(path)
            self.assertEqual(store.wcl_record("raid-helper", "1", t)["score"]["median"], 72.3)
            self.assertIsNone(store.wcl_record("raid-helper", "1", self.target(raid="20")))
            self.assertIsNone(store.wcl_record("raid-helper", "1", self.target(spec="frost")))
            store.update(
                "raid-helper",
                "1",
                label="Player",
                rank="",
                notes="",
                confirmed={},
                low_priority=True,
            )
            self.assertEqual(store.wcl_record("raid-helper", "1", t)["score"]["median"], 72.3)
            store.link_wcl("raid-helper", "1", t, 456)
            self.assertIsNone(store.wcl_record("raid-helper", "1", t)["score"])
            with self.assertRaises(ValueError):
                store.save_wcl_score("raid-helper", "1", t, 123, score)
            store.unlink_wcl("raid-helper", "1", t)
            self.assertIsNone(ProfileStore(path).wcl_record("raid-helper", "1", t))
            self.assertNotIn("test-token", path.read_text())


class ParseNight(unittest.TestCase):
    def setUp(self):
        self.c = config()
        self.c["solver"].update(time_limit_seconds=6, num_workers=1, absolute_gap_points=0)
        self.c["solver"]["early_stop"]["enabled"] = False
        self.c["parse_night"] = dict(
            enabled=True, night="n1", raid_type="10", metric="median", weight=10
        )
        self.roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] + [("dps", "mage", "fire")] * 6
        self.rows = [row(i, r, cl, sp, n1_10="yes") for i, (r, cl, sp) in enumerate(self.roles * 2)]
        self.cache = {
            str(i): [self.record(r, 90 if i < 10 else 30)] for i, r in enumerate(self.rows)
        }

    def record(self, r, score, raid="10"):
        from raid_wcl import ZONES, metric_for, spec_for

        t = dict(
            signup_name=r["character"],
            **{"class": r["class"]},
            spec=r["spec"],
            role=r["role"],
            raid_type=raid,
        )
        return dict(
            target=t,
            character_id=100 + int(r["player"]),
            score=dict(
                status="ok",
                character_name=r["character"],
                median=score,
                best=min(100, score + 5),
                metric=metric_for(t),
                query_spec=spec_for(t),
                zone_id=ZONES[raid][0],
                size=ZONES[raid][1],
                updated_at="2026-12-21T12:00:00+00:00",
            ),
        )

    def players(self, cache=None):
        import raid_parse as parse

        records = parse.restrict_records(
            self.rows, "raid-helper", self.c, self.cache if cache is None else cache
        )
        return rb.players_from_rows(
            self.rows, self.c["nights"], self.c["raids"], parse_records=records
        )

    def test_concentrates_only_target_preserves_two_raids_and_editor_score(self):
        c = self.c
        players = self.players()
        result = rb.solve(players, c, [], [])
        self.assertEqual(set(result["active_raids"]), {("n1", "10"), ("n1", "10__run2")})
        self.assertEqual(
            {p.name for p, r in result["slots"]["n1", "10"]},
            {str(i) for i in range(10)},
        )
        self.assertEqual(result["parse_summary"]["points"], 9000)
        self.assertEqual(result["parse_summary"]["average"], 90)
        self.assertEqual(len(result["slots"]["n1", "10__run2"]), 10)
        output = serialize_result(rb, players, result, c, [], [], [], "", {})
        self.assertEqual(sum("parse_summary" in r for r in output["rosters"]), 1)
        editor = RosterEditor(
            dict(
                output,
                planning_rows=self.rows,
                planning_buffs={"buffs": [], "group_buffs": []},
                planning_parse_records=self.cache,
            ),
            dict(config=c),
        )
        self.assertEqual(editor.current["points"]["parse_night"], 9000)
        self.assertEqual(editor.current["score"], result["solver_stats"]["score"])
        a = next(k for k, v in editor.layout.items() if any(p == "4" for p, r in v))
        b = next(k for k, v in editor.layout.items() if any(p == "14" for p, r in v))
        editor.move("4", a, b, swap_pid="14")
        self.assertEqual(editor.current["points"]["parse_night"], 8400)
        self.assertEqual(
            next(
                r["parse_summary"]["points"]
                for r in editor.result()["rosters"]
                if "parse_summary" in r
            ),
            8400,
        )

    def test_exact_match_and_unknown_vs_zero(self):
        import raid_parse as parse

        r = self.rows[0]
        cache = {"0": [self.record(r, 0), self.record(r, 99, "20")]}
        p = self.players(cache)[0]
        mode = parse.settings(self.c)
        self.assertEqual(parse.actual_percentile(p, "tank", "10", "median"), 0)
        self.assertEqual(parse.points(p, "tank", mode), 0)
        self.assertEqual(parse.points(p, "dps", mode), 300)
        self.assertEqual(parse.points(self.players({})[0], "tank", mode), 300)
        self.assertEqual(len(p.parse_records), 1)
        self.assertEqual(parse.restrict_records(self.rows, "demo", self.c, self.cache), {})
        unverified = [dict(r, profile_id_stable="no") for r in self.rows]
        self.assertEqual(parse.restrict_records(unverified, "raid-helper", self.c, self.cache), {})
        self.assertEqual(parse.points(p, "tank", dict(mode, metric="best")), 50)

    def test_off_is_unchanged_and_missing_scores_rejected(self):
        with self.assertRaisesRegex(ValueError, "No matching saved parses"):
            rb.solve(self.players({}), self.c, [], [])
        self.c["parse_night"]["enabled"] = False
        a = rb.solve_once(self.players(), self.c, [], [], use_groups=False)
        b = rb.solve_once(self.players({}), self.c, [], [], use_groups=False)
        self.assertEqual(a["solver_stats"]["score"], b["solver_stats"]["score"])
        self.assertNotIn("parse_summary", a)

    def test_worker_uses_saved_snapshot_without_lookup(self):
        self.rows = self.rows[:10]
        self.cache = {k: v for k, v in self.cache.items() if int(k) < 10}
        with tempfile.TemporaryDirectory():
            week = snapshot(self.rows)
            request = dict(config=self.c, snapshot=week, wcl_cache=self.cache)
            with mock.patch(
                "raid_wcl.WCLClient.fetch",
                side_effect=AssertionError("Unexpected network lookup"),
            ):
                output = run(request)
            self.assertEqual(output["metrics"]["raids"], 1)
            self.assertEqual(output["planning_parse_records"], self.cache)
            target = next(r for r in output["rosters"] if r.get("parse_summary"))
            self.assertEqual(target["parse_summary"]["known"], 10)
            self.assertEqual(target["parse_summary"]["average"], 90)
            self.assertIn("PARSE NIGHT", output["report"])
            editor = RosterEditor(output, request)
            self.assertEqual(editor.current["score"], output["stats"][-1]["score"])

    def test_known_but_nonviable_target(self):
        self.rows = [row(i, "dps", "mage", "fire", n1_10="yes") for i in range(10)]
        self.cache = {str(i): [self.record(r, 99)] for i, r in enumerate(self.rows)}
        with self.assertRaisesRegex(ValueError, "No viable Parse Night schedule"):
            rb.solve(self.players(), self.c, [], [])

    def test_invalid_target_and_unavailable_target(self):
        import raid_parse as parse

        self.c["parse_night"]["weight"] = 0
        with self.assertRaises(ValueError):
            parse.settings(self.c)
        self.c["parse_night"].update(weight=10, night="n2")
        with self.assertRaisesRegex(ValueError, "No matching saved parses"):
            rb.solve(self.players(), self.c, [], [])


class LowRosterPriority(unittest.TestCase):
    def setUp(self):
        self.c = config()
        self.c["solver"].update(time_limit_seconds=5, num_workers=1, absolute_gap_points=0)
        self.c["solver"]["early_stop"]["enabled"] = False
        self.roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] + [("dps", "mage", "fire")] * 6

    def rows(self, extra=False, **marks):
        roles = self.roles + ([("dps", "mage", "fire")] if extra else [])
        return [row(i, r, cl, sp, **marks) for i, (r, cl, sp) in enumerate(roles)]

    def players(self, rows, flagged=()):
        return rb.players_from_rows(
            rows, self.c["nights"], self.c["raids"], low_priority_ids=flagged
        )

    def test_profile_persistence_legacy_default_and_identity_scope(self):
        from player_profiles import restrict_flagged

        c = self.c
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.json"
            path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "profiles": {"raid-helper": {"4": {"notes": "private"}}},
                    }
                )
            )
            store = ProfileStore(path)
            self.assertFalse(store.data["raid-helper"]["4"]["low_priority"])
            fields = dict(label="", rank="", notes="Private reason", confirmed={})
            store.update("raid-helper", "4", **fields, low_priority=True)
            store = ProfileStore(path)
            self.assertEqual(store.low_priority_ids("raid-helper"), ["4"])
            later = row(4, "dps", "warlock", "destruction", n2_20="yes", profile_id_stable="yes")
            later["character"] = "Alt"
            store.observe([later], "raid-helper", c["nights"], c["raids"])
            self.assertEqual(ProfileStore(path).low_priority_ids("raid-helper"), ["4"])
            self.assertEqual(restrict_flagged([later], "raid-helper", ["4", "missing"]), ["4"])
            self.assertEqual(
                restrict_flagged([dict(later, profile_id_stable="no")], "raid-helper", ["4"]),
                [],
            )
            self.assertEqual(
                restrict_flagged([dict(later, hypothetical="yes")], "raid-helper", ["4"]),
                [],
            )
            store.update("raid-helper", "4", **fields)  # old caller must not clear flag
            self.assertEqual(store.low_priority_ids("raid-helper"), ["4"])
            with self.assertRaises(ValueError):
                store.update("raid-helper", "4", **fields, low_priority="false")
            store.update("raid-helper", "4", **fields, low_priority=False)
            self.assertEqual(ProfileStore(path).low_priority_ids("raid-helper"), [])

    def test_flagged_spare_benched_but_essential_tank_still_rostered(self):
        players = self.players(self.rows(extra=True, n1_10="yes"), ["0", "4"])
        result = rb.solve(players, self.c, [], [])
        roster = result["slots"]["n1", "10"]
        self.assertEqual(len(roster), 10)
        ids = {p.name for p, _ in roster}
        self.assertIn("0", ids)
        self.assertNotIn("4", ids)
        self.assertEqual(next(r for p, r in roster if p.name == "0"), "tank")

    def test_all_attendance_bonuses_removed_for_low_priority(self):
        c = self.c
        c["bench_rotation_enabled"] = True
        # Two distinct raid types of the same capacity for a deterministic
        # small test; the real deployment keeps its 10/20-man settings.
        c["raids"]["20"] = dict(c["raids"]["10"], name="Test second raid type")
        rows = self.rows(n1_10="yes", n2_20="yes")
        w = c["weights"]
        w["everyone_placed"] = 1234
        credits = {"4": {"10": 2, "20": 1, "both": 3}}

        def players(flagged=()):
            return rb.players_from_rows(
                rows, c["nights"], c["raids"], low_priority_ids=flagged, rotation_credits=credits
            )

        base = rb.solve(players(), c, [], [])
        result = rb.solve(players(["4"]), c, [], [])
        removed = (
            1234
            + w["both_raids"]
            + 2 * w["bench_rotation_10"]
            + w["bench_rotation_20"]
            + 3 * w["bench_rotation_both"]
        )
        self.assertEqual(result["solver_stats"]["score"], base["solver_stats"]["score"] - removed)
        self.assertEqual(sum(len(m) for m in result["slots"].values()), 20)
        output = serialize_result(rb, players(["4"]), result, c, [], [], [], "", {})
        flagged = next(p for p in output["players"] if p["player_id"] == "4")
        self.assertTrue(flagged["both"])
        self.assertEqual(flagged["rotation_credits"], credits["4"])
        self.assertEqual(sum(flagged["rotation_points"].values()), 0)
        editor = RosterEditor(
            dict(
                output,
                planning_rows=rows,
                planning_buffs={"buffs": [], "group_buffs": []},
                planning_low_priority_ids=["4"],
                planning_rotation_credits=credits,
            ),
            dict(config=c, low_priority_ids=[]),
        )
        self.assertEqual(editor.current["points"]["everyone_placed"], 9 * 1234)
        self.assertEqual(editor.current["points"]["both_raids"], 0)
        for key in ("bench_rotation_10", "bench_rotation_20", "bench_rotation_both"):
            self.assertEqual(editor.current["points"][key], 0)
        self.assertEqual(editor.current["points"]["confirmed_signup"], 20 * w["confirmed_signup"])
        self.assertEqual(editor.current["points"]["fill_slot"], 20 * w["fill_slot"])
        self.assertEqual(editor.current["score"], result["solver_stats"]["score"])

    def test_gui_request_uses_flag_independently_of_offspec_checkbox(self):
        from raid_gui import RaidApp

        c = self.c
        with tempfile.TemporaryDirectory() as tmp:
            store = ProfileStore(Path(tmp) / "profiles.json")
            store.observe(self.rows(n1_10="yes"), "raid-helper", c["nights"], c["raids"])
            store.update(
                "raid-helper",
                "4",
                label="",
                rank="",
                notes="private",
                confirmed={},
                low_priority=True,
            )
            app = mock.Mock()
            app.cfg = c
            app.profile_store = store
            app.recruits = []
            app.minutes.get.return_value = "1"
            app.patience.get.return_value = "60"
            app.improvement.get.return_value = "40"
            app.adaptive.get.return_value = True
            app.cross_role.get.return_value = True
            app.tentative.get.return_value = True
            app.event_text.get.return_value = "123456789012345678"
            app.relationship_budget.get.return_value = "40"
            app.relationship_enabled.get.return_value = False
            app.use_profiles.get.return_value = False
            app.bench_rotation_enabled.get.return_value = False
            request = RaidApp.request(app)
            self.assertEqual(request["low_priority_ids"], ["4"])
            self.assertEqual(request["saved_offspecs"], {})
            self.assertNotIn("private", json.dumps(request))
            self.assertFalse(request["config"]["bench_rotation_enabled"])
            self.assertFalse(c["bench_rotation_enabled"])
            self.assertEqual(request["config"]["weights"], c["weights"])
            app.bench_rotation_enabled.get.return_value = True
            self.assertTrue(RaidApp.request(app)["config"]["bench_rotation_enabled"])

    def test_worker_snapshot_editor_swap_and_export_privacy(self):
        from raid_discord import messages

        c = self.c
        rows = self.rows(extra=True, n1_10="yes")
        with tempfile.TemporaryDirectory():
            week = snapshot(rows)
            q = dict(
                config=c,
                snapshot=week,
                recruits=[],
                low_priority_ids=["4", "unknown"],
            )
            result = run(q)
            self.assertEqual(result["planning_low_priority_ids"], ["4"])
            editor = RosterEditor(result, dict(q, low_priority_ids=[]))
            self.assertEqual(editor.current["score"], result["stats"][-1]["score"])
            party = next(k for k, v in editor.layout.items() if any(pid == "5" for pid, r in v))
            before = editor.current["score"]
            editor.move("4", ("n1", None, None), party, "5")
            self.assertEqual(editor.current["score"], before - c["weights"]["everyone_placed"])
            edited = editor.result()
            self.assertEqual(edited["planning_low_priority_ids"], ["4"])
            raid = next(r for r in edited["rosters"] if not r["cancelled"])
            self.assertTrue(any(p["player_id"] == "4" for p in raid["members"]))
            self.assertNotIn("low_priority", json.dumps(raid))
            self.assertNotIn("priority", " ".join(messages(edited, raid)).lower())
            editor.undo()
            self.assertEqual(editor.current["score"], before)


class ExactPartyBuffs(unittest.TestCase):
    def setUp(self):
        self.c = config()
        self.data = json.loads((ROOT / "config" / "buffs.json").read_text())
        self.gbuffs = self.data["group_buffs"]
        self.water = [b for b in self.gbuffs if b.get("slot") == "shaman_water"]

    def members(self, roles):
        rows = [row(i, r, cl, sp, n1_10="yes") for i, (r, cl, sp) in enumerate(roles)]
        return [(p, p.role) for p in rb.players_from_rows(rows, self.c["nights"], self.c["raids"])]

    def fixed_model(self, members, buffs, weight=1, excluded=()):
        # Deliberately no objective: every feasible incumbent must have
        # correct current-slot values, not just a proven optimal solution.
        m = rb.cp_model.CpModel()
        entries = [(p, r, m.NewBoolVar(f"member{i}")) for i, (p, r) in enumerate(members)]
        for i, (_, _, v) in enumerate(entries):
            m.Add(v == int(i not in excluded))
        term = rb.party_buff_score_term(m, entries, buffs, 5, weight, "test")
        solver = rb.cp_model.CpSolver()
        self.assertEqual(solver.Solve(m), rb.cp_model.OPTIMAL)
        return solver.Value(term)

    def test_water_totems_and_auras_exact_without_optimization(self):
        caster = [
            ("healer", "shaman", "restoration"),
            ("healer", "priest", "holy"),
            ("dps", "mage", "fire"),
            ("dps", "warlock", "destruction"),
            ("dps", "druid", "balance"),
        ]
        melee = [
            ("dps", "shaman", "enhancement"),
            ("dps", "warrior", "fury"),
            ("dps", "rogue", "combat"),
            ("dps", "warrior", "arms"),
            ("dps", "rogue", "assassination"),
        ]
        dual = caster[:4] + [("dps", "shaman", "elemental")]
        for roles, expected, names in zip(
            (caster, melee, dual),
            (48, 5, 53),
            (
                {"Mana Spring Totem"},
                {"Healing Stream Totem"},
                {"Mana Spring Totem", "Healing Stream Totem"},
            ),
        ):
            members = self.members(roles)
            exact, active = rb.party_effects(members, self.water, 1)
            self.assertEqual(exact, expected)
            self.assertEqual({name for name, _ in active}, names)
            self.assertEqual(self.fixed_model(members, self.water), exact)
            if len(active) == 2:
                self.assertEqual(len({p for _, providers in active for p in providers}), 2)
        self.assertEqual(self.fixed_model(self.members(caster), self.water, excluded=(0,)), 0)
        paladins = [
            ("tank", "paladin", "protection"),
            ("healer", "paladin", "holy"),
            ("dps", "paladin", "retribution"),
            ("dps", "mage", "fire"),
            ("healer", "priest", "holy"),
        ]
        for roles in (caster, melee, dual, paladins, paladins[:1], paladins[3:], []):
            for weight in (0, 1, 3):
                members = self.members(roles)
                exact, _ = rb.party_effects(members, self.gbuffs, weight)
                self.assertEqual(self.fixed_model(members, self.gbuffs, weight), exact)

    def test_fixed_roster_correction_and_score_provenance(self):
        members = self.members(
            [
                ("healer", "shaman", "restoration"),
                ("healer", "priest", "holy"),
                ("dps", "mage", "fire"),
                ("dps", "warlock", "destruction"),
                ("dps", "druid", "balance"),
            ]
        )
        result = dict(
            groups={("n1", "10"): {0: members}},
            group_buffs={("n1", "10", 0): [("Healing Stream Totem", ["P0"])]},
            solver_stats={"score": 100, "bound": 200, "pass": "Parties"},
            optimal=False,
        )
        rb.finalize_party_buffs(result, self.water, 1, 5)
        self.assertEqual(result["solver_stats"]["score"], 143)
        self.assertEqual(result["solver_stats"]["raw_score"], 100)
        self.assertEqual(result["solver_stats"]["bound"], 200)
        self.assertEqual(result["solver_stats"]["party_buff_correction"], 43)
        self.assertEqual(result["group_buffs"][("n1", "10", 0)], [("Mana Spring Totem", ["P0"])])

    def test_solver_editor_scores_and_recommendations_agree(self):
        c = self.c
        c["solver"].update(time_limit_seconds=3, num_workers=1, absolute_gap_points=39)
        c["solver"]["early_stop"]["enabled"] = False
        roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "shaman", "restoration"),
            ("healer", "paladin", "holy"),
            ("dps", "mage", "fire"),
            ("dps", "warlock", "destruction"),
            ("dps", "priest", "shadow"),
            ("dps", "shaman", "elemental"),
            ("dps", "rogue", "combat"),
            ("dps", "hunter", "marksmanship"),
        ]
        rows = [row(i, r, cl, sp, n1_10="yes") for i, (r, cl, sp) in enumerate(roles)]
        players = rb.players_from_rows(rows, c["nights"], c["raids"])
        result = rb.solve(players, c, self.data["buffs"], self.gbuffs)
        output = serialize_result(rb, players, result, c, self.data["buffs"], [], [], "", {})
        editor = RosterEditor(
            dict(output, planning_rows=rows, planning_buffs=self.data), dict(config=c)
        )
        self.assertEqual(editor.current["score"], result["solver_stats"]["score"])
        self.assertEqual(
            editor.current["points"]["group_buff_base"],
            result["solver_stats"]["party_buff_points"],
        )
        self.assertEqual(result["solver_stats"]["party_buff_correction"], 0)
        self.assertLessEqual(
            result["solver_stats"]["score"], result["solver_stats"]["bound"] + 1e-6
        )
        for key, active in editor.current["raw"]["group_buffs"].items():
            self.assertEqual(active, result["group_buffs"][key])
        c["relationships"].update(max_score_loss=0, time_limit_seconds=3)
        candidate = rb.solve_once(
            players,
            c,
            self.data["buffs"],
            self.gbuffs,
            hint=result["xvals"],
            relationship_pairs=[dict(a="0", b="1", kind="friend")],
            baseline=result,
        )
        self.assertIsNotNone(candidate)
        self.assertGreaterEqual(candidate["solver_stats"]["score"], result["solver_stats"]["score"])
        self.assertEqual(candidate["solver_stats"]["party_buff_correction"], 0)
        self.assertEqual(
            candidate["solver_stats"]["party_buff_points"],
            sum(
                rb.party_effects(m, self.gbuffs, 1)[0]
                for groups in candidate["groups"].values()
                for m in groups.values()
            ),
        )


class GuiLayout(unittest.TestCase):
    def test_result_windows_and_warning_count(self):
        from raid_gui import RaidApp

        app = mock.Mock()
        app.running = False
        app.result = None
        app.result_buttons = [mock.Mock() for _ in range(3)]
        app.result_windows = {"players": mock.Mock()}
        RaidApp.update_result_buttons(app)
        RaidApp.open_result_window(app, "players")
        app.result_windows["players"].deiconify.assert_not_called()
        for button in app.result_buttons:
            button.configure.assert_called_with(state="disabled")
        app.result = {
            "warnings": ["Event warning"],
            "players": [{"name": "Example", "warnings": ["Conflict"]}],
        }
        RaidApp.update_result_buttons(app)
        for button in app.result_buttons:
            button.configure.assert_called_with(state="normal")
        RaidApp.open_result_window(app, "players")
        app.result_windows["players"].deiconify.assert_called_once()
        app.result_windows["players"].lift.assert_called_once()
        self.assertEqual(RaidApp.render_signup_warnings(app), 2)
        app.warning_button.configure.assert_called_once_with(text="Signup warnings (2)…")
        app.running = True
        RaidApp.update_result_buttons(app)
        for button in app.result_buttons:
            button.configure.assert_called_with(state="disabled")

    def test_inline_scoring_weights_validate_before_apply(self):
        from raid_gui import RaidApp

        app = mock.Mock()
        app.cfg = {"weights": {"fill_slot": 10}}
        app.weight_fields = {"fill_slot": mock.Mock()}
        for invalid in ("oops", "-1", "1000001"):
            app.weight_fields["fill_slot"].get.return_value = invalid
            with mock.patch("raid_gui.messagebox.showerror") as error:
                RaidApp.apply_weights(app)
                error.assert_called_once()
            self.assertEqual(app.cfg["weights"], {"fill_slot": 10})
        app.weight_fields["fill_slot"].get.return_value = "25"
        RaidApp.apply_weights(app)
        self.assertEqual(app.cfg["weights"], {"fill_slot": 25})
        app.update_calculate_button.assert_called_once()

    def test_screen_dimensions_and_footer_wrapping(self):
        from raid_gui_layout import button_rows, window_dimensions

        self.assertEqual(
            window_dimensions((1920, 1080), (1240, 820), (970, 540)),
            ((1240, 820), (970, 540)),
        )
        self.assertEqual(
            window_dimensions((1024, 600), (1240, 820), (970, 540)),
            ((964, 500), (964, 500)),
        )
        for screen in ((800, 600), (1280, 720), (1366, 768), (3840, 2160)):
            for preferred, minimum in (
                ((1240, 820), (970, 540)),
                ((1450, 900), (850, 520)),
                ((600, 710), (420, 320)),
            ):
                size, mins = window_dimensions(screen, preferred, minimum)
                self.assertTrue(all(0 < m <= s < d for m, s, d in zip(mins, size, screen)))
        self.assertEqual(button_rows([150, 120, 100, 90], 500), [[0, 1, 2, 3]])
        self.assertEqual(button_rows([150, 120, 100, 90], 300), [[0, 1], [2, 3]])
        self.assertEqual(button_rows([200, 100], 100), [[0], [1]])

    def test_selected_tabs_have_larger_state_specific_style(self):
        from raid_gui import configure_style

        with mock.patch("raid_gui.ttk.Style") as style:
            configure_style(mock.Mock())
        tab_map = next(
            call.kwargs
            for call in style.return_value.map.call_args_list
            if call.args == ("TNotebook.Tab",)
        )
        pads = dict(tab_map["padding"])
        fonts = dict(tab_map["font"])
        self.assertTrue(all(a > b for a, b in zip(pads["selected"], pads["!selected"])))
        self.assertGreater(fonts["selected"][1], fonts["!selected"][1])
        self.assertEqual(fonts["selected"][2], "bold")

    def test_dark_theme_text_contrast_and_widget_states(self):
        import raid_gui_layout as palette
        from raid_gui import configure_style

        def lum(color):
            rgb = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
            rgb = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
            return sum(a * b for a, b in zip(rgb, (0.2126, 0.7152, 0.0722)))

        def ratio(a, b):
            high, low = sorted((lum(a), lum(b)), reverse=True)
            return (high + 0.05) / (low + 0.05)

        for surface in (
            palette.BG,
            palette.CARD,
            palette.INPUT,
            palette.CONTROL,
            palette.HOVER,
            palette.SELECT,
            palette.PRIMARY,
            palette.PRIMARY_HOVER,
            palette.TANK_ROW,
            palette.HEALER_ROW,
            palette.VACANT_ROW,
        ):
            self.assertGreaterEqual(ratio(palette.INK, surface), 4.5, surface)
            self.assertLess(lum(surface), 0.2)
        for color, surface in (
            (palette.MUTED, palette.BG),
            (palette.MUTED, palette.CONTROL),
            (palette.ACCENT, palette.CARD),
            (palette.DISABLED, palette.CARD),
        ):
            self.assertGreaterEqual(ratio(color, surface), 4.5)
        root = mock.Mock()
        with mock.patch("raid_gui.ttk.Style") as style:
            configure_style(root)
        root.option_add.assert_any_call("*Text.background", palette.INPUT)
        root.option_add.assert_any_call("*Listbox.foreground", palette.INK)
        root.option_add.assert_any_call("*TCombobox*Listbox.background", palette.INPUT)
        for name in ("TEntry", "TCombobox", "TSpinbox"):
            mapping = next(
                call.kwargs
                for call in style.return_value.map.call_args_list
                if call.args == (name,)
            )
            self.assertEqual(dict(mapping["fieldbackground"])["readonly"], palette.INPUT)
        tree_config = next(
            call.kwargs
            for call in style.return_value.configure.call_args_list
            if call.args == ("Treeview",)
        )
        self.assertEqual(tree_config["fieldbackground"], palette.INPUT)
        self.assertEqual(tree_config["foreground"], palette.INK)

    def test_run_controls_visible_at_minimum_size_and_across_tabs(self):
        try:
            import tkinter as tk

            from raid_gui import RaidApp, startup_event_refs
        except ImportError as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"No graphical display: {e}")
        try:
            with mock.patch("raid_gui.ProfileStore", return_value=None):
                app = RaidApp(root)
            self.assertEqual(
                app.event_text.get("1.0", "end").strip().splitlines(),
                startup_event_refs(),
            )
            root.geometry("970x540")
            app.status.set("Optimizing raid assignments… " * 15)
            app.timer.set("59:59")
            root.update_idletasks()
            self.assertFalse(app.progress.winfo_ismapped())
            app.progress.grid()
            app.progress.start(12)
            for tab in (app.setup, app.rosters, app.player_management, app.settings):
                app.tabs.select(tab)
                root.update_idletasks()
                root.update()
                for widget in (
                    app.run_button,
                    app.cancel_button,
                    app.reset_week_button,
                    app.progress,
                    app.status_label,
                ):
                    self.assertTrue(widget.winfo_ismapped())
                    self.assertGreater(widget.winfo_width(), 5)
                    self.assertGreaterEqual(widget.winfo_rootx(), root.winfo_rootx())
                    self.assertLessEqual(
                        widget.winfo_rootx() + widget.winfo_width(),
                        root.winfo_rootx() + root.winfo_width(),
                    )
                    self.assertLessEqual(
                        widget.winfo_rooty() + widget.winfo_height(),
                        root.winfo_rooty() + root.winfo_height(),
                    )
                self.assertGreater(app.progress.winfo_width(), 50)
            app.finish()
            root.update_idletasks()
            self.assertFalse(app.progress.winfo_ismapped())
        finally:
            root.destroy()

    def test_visual_editor_and_export_widgets(self):
        try:
            import tkinter as tk

            from raid_discord_ui import DiscordExportDialog
            from raid_gui import configure_style
            from raid_visual_editor_ui import VisualRosterEditorDialog
        except ImportError as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"No graphical display: {e}")
        try:
            from types import SimpleNamespace

            configure_style(root)
            c = config()
            roles = (
                [
                    ("tank", "warrior", "protection"),
                    ("tank", "druid", "feral"),
                    ("healer", "priest", "holy"),
                    ("healer", "shaman", "restoration"),
                ]
                + [("dps", "mage", "fire")] * 5
                + [("dps", "hunter", "marksmanship")]
            )
            rows = [row(i, r, cl, s, n1_10="yes") for i, (r, cl, s) in enumerate(roles)]
            rows.append(row(10, "dps", "mage", "fire", n1_10="yes"))
            members = [
                dict(
                    player_id=str(i),
                    name=f"P{i}",
                    role=r,
                    cls=cl,
                    spec=s,
                    offspec=False,
                )
                for i, (r, cl, s) in enumerate(roles)
            ]
            raid = dict(
                night_key="n1",
                night="Tuesday",
                name="Barrow Deeps",
                raid_type="10",
                run=1,
                size=10,
                cancelled=False,
                roles={"tank": 2, "healer": 2, "dps": 6},
                members=members,
                groups=[
                    dict(number=1, members=members[:5]),
                    dict(number=2, members=members[5:]),
                ],
            )
            app = SimpleNamespace(
                root=root,
                result=dict(rosters=[raid], planning_rows=rows, profile_source="raid-helper"),
                last_successful_request=dict(config=c, cross_role=True),
            )
            board = VisualRosterEditorDialog(app)
            root.update_idletasks()
            root.update()
            a = ("n1", "10", 0)
            b = ("n1", "10", 1)

            def event_for(node):
                x1, y1, x2, y2 = next(box for box, target in board.targets if target == node)
                return SimpleNamespace(
                    x=int((x1 + x2) / 2 - board.canvas.canvasx(0)),
                    y=int((y1 + y2) / 2 - board.canvas.canvasy(0)),
                )

            self.assertEqual(len(board.cards), 11)
            # Hide bench: no bench cards or drop targets; ticking it off brings them back.
            layout = deepcopy(board.editor.layout)
            bench_node = next(node for node in board.cards if node[0][1] is None)
            board.node = bench_node
            board.selection()
            board.hide_bench.set(True)
            board.toggle_bench()
            self.assertEqual(len(board.cards), 10)
            self.assertFalse([t for _, t in board.targets if t[0][1] is None])
            self.assertIsNone(board.node)
            self.assertEqual(board.editor.layout, layout)
            again = VisualRosterEditorDialog(app)
            self.assertTrue(again.hide_bench.get())
            again.window.destroy()
            board.hide_bench.set(False)
            board.toggle_bench()
            self.assertEqual(len(board.cards), 11)
            self.assertIn(bench_node, board.cards)
            self.assertFalse(app.hide_bench)

            # Sunday has no raid: hidden until asked for, and remembered.
            def nights():
                texts = {
                    board.canvas.itemcget(i, "text")
                    for i in board.canvas.find_all()
                    if board.canvas.type(i) == "text"
                }
                return texts & {"Tuesday", "Sunday"}

            self.assertEqual(nights(), {"Tuesday"})
            self.assertEqual({t[0][0] for _, t in board.targets}, {"n1"})
            board.show_empty_nights.set(True)
            board.toggle_empty_nights()
            self.assertEqual(nights(), {"Tuesday", "Sunday"})
            self.assertTrue(app.show_empty_nights)
            board.node = (("n2", None, None), "1")
            board.show_empty_nights.set(False)
            board.toggle_empty_nights()
            self.assertEqual(nights(), {"Tuesday"})
            self.assertIsNone(board.node)
            # A raid that loses a player while being edited keeps its night on the board.
            seats = board.editor.layout[a]
            taken = seats.pop()
            self.assertEqual(list(board.shown_nights()), ["n1"])
            seats.append(taken)
            self.assertEqual(board.editor.layout, layout)
            root.update()
            original_geometry = board.window.geometry()
            board.maximize_btn.invoke()
            root.update()
            self.assertEqual(board.maximize_btn.cget("text"), "Restore window")
            self.assertGreaterEqual(
                board.window.winfo_width(), int(original_geometry.split("x")[0])
            )
            board.maximize_btn.invoke()
            root.update()
            self.assertEqual(board.window.geometry(), original_geometry)
            self.assertEqual(board.maximize_btn.cget("text"), "Maximize window")

            def dimensions(node):
                x1, y1, x2, y2 = next(box for box, target in board.targets if target == node)
                return x2 - x1, y2 - y1

            raid_node = (a, "4")
            bench_node = (("n1", None, None), "10")
            raid_size = dimensions(raid_node)
            bench_size = dimensions(bench_node)
            for zoom in (80, 120, 100):
                board.set_zoom(zoom)
                root.update()
                self.assertEqual(board.zoom_reset.cget("text"), f"{zoom}%")
                for actual, normal in zip(dimensions(raid_node), raid_size):
                    self.assertAlmostEqual(actual, normal * zoom / 100)
                for actual, normal in zip(dimensions(bench_node), bench_size):
                    self.assertAlmostEqual(actual, normal * zoom / 100)
                self.assertEqual(board.at(event_for(bench_node)), bench_node)
                self.assertEqual(board.at(event_for(raid_node)), raid_node)
                # The rendered card and text scale, not just the hit rectangles.
                expected_font = board.names if zoom == 100 else board.zoom_names
                for node in (raid_node, bench_node):
                    x1, y1, x2, y2 = next(box for box, target in board.targets if target == node)
                    self.assertAlmostEqual(max(board.canvas.coords(board.cards[node])[::2]), x2)
                    self.assertAlmostEqual(max(board.canvas.coords(board.cards[node])[1::2]), y2)
                    self.assertIn(
                        str(expected_font),
                        [
                            board.canvas.itemcget(item, "font")
                            for item in board.canvas.find_overlapping(x1, y1, x2, y2)
                            if board.canvas.type(item) == "text"
                        ],
                    )
                _, _, max_x, max_y = (float(v) for v in board.canvas.cget("scrollregion").split())
                self.assertTrue(
                    all(box[2] <= max_x and box[3] <= max_y for box, _ in board.targets)
                )
                source = event_for(raid_node)
                dest = event_for((b, "5"))
                board.press(source)
                board.motion(dest)
                board.release(dest)
                self.assertIn(("4", "dps"), board.editor.layout[b])
                self.assertIn(("5", "dps"), board.editor.layout[a])
                board.undo()
                self.assertIn(("4", "dps"), board.editor.layout[a])
                # A zoomed bench card can replace a raid card and Undo restores both.
                board.press(event_for(bench_node))
                board.motion(event_for(raid_node))
                board.release(event_for(raid_node))
                self.assertIn(("10", "dps"), board.editor.layout[a])
                self.assertIn("4", board.editor.bench("n1"))
                board.undo()
                self.assertIn("10", board.editor.bench("n1"))
                self.assertIn(("4", "dps"), board.editor.layout[a])
            board.set_zoom(1)
            self.assertEqual(board.zoom, 60)
            self.assertEqual(str(board.zoom_out.cget("state")), "disabled")
            board.set_zoom(999)
            self.assertEqual(board.zoom, 160)
            self.assertEqual(str(board.zoom_in.cget("state")), "disabled")
            board.zoom_reset.invoke()
            self.assertEqual(board.zoom, 100)
            board.zoom_wheel(SimpleNamespace(delta=-120))
            self.assertEqual(board.zoom, 90)
            board.zoom_reset.invoke()
            board.reset()
            self.assertIn(("5", "dps"), board.editor.layout[b])
            board.window.destroy()
            ping = "123456789012345670"
            for person in (rows[0], *(m for m in members if m["player_id"] == "0")):
                person["player" if "player" in person else "player_id"] = ping
            export = DiscordExportDialog(app)
            root.update_idletasks()
            root.update()
            self.assertEqual(export.full_image.size, (1220, 536))
            self.assertIsNotNone(export.image_photo)
            self.assertTrue(export.image_canvas.find_all())
            self.assertEqual(export.preview.get("1.0", "end-1c"), "<@123456789012345670>")
            export.copy_message_button.invoke()
            self.assertEqual(root.clipboard_get(), "<@123456789012345670>")
            rows[0]["profile_id_stable"] = "no"
            export.refresh()
            self.assertEqual(export.preview.get("1.0", "end-1c"), "")
            self.assertEqual(str(export.copy_message_button.cget("state")), "disabled")
            self.assertIsNotNone(export.full_image)
            self.assertEqual(len(export.items), 1)  # one raid: nothing to combine
            export.window.destroy()

            # Several raids: a last entry with every roster in one image and no pings.
            rows[0]["profile_id_stable"] = "yes"
            first = app.result["rosters"][0]
            app.result["rosters"] = [
                first,
                dict(first, night="Thursday", run=2),
                dict(first, night="Friday", cancelled=True),
            ]
            export = DiscordExportDialog(app)
            self.assertEqual(export.combo.current(), 0)  # a single raid is still the default
            labels = export.combo.cget("values")
            self.assertEqual((len(labels), labels[-1]), (3, "All raids · image only"))
            export.step(5)
            self.assertEqual(export.combo.current(), 2)
            self.assertEqual(export.full_image.size, (1220, 1072))
            self.assertEqual(export.preview.get("1.0", "end-1c"), "")
            self.assertEqual(str(export.copy_message_button.cget("state")), "disabled")
            self.assertEqual(str(export.copy_image_button.cget("state")), "normal")
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "all.png"
                with mock.patch(
                    "raid_discord_ui.filedialog.asksaveasfilename", return_value=str(path)
                ) as ask:
                    export.save_image()
                self.assertEqual(ask.call_args.kwargs["initialfile"], "All_raids.png")
                self.assertTrue(path.is_file())
            export.step(-1)
            self.assertEqual(export.full_image.size, (1220, 536))
            self.assertIn("<@", export.preview.get("1.0", "end-1c"))
            export.window.destroy()
        finally:
            root.destroy()

    def test_high_dpi_minimum_keeps_roster_usable(self):
        import tkinter as tk

        from raid_gui import RaidApp

        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"No graphical display: {e}")
        try:
            root.tk.call("tk", "scaling", 2.0)
            with tempfile.TemporaryDirectory() as tmp:
                with mock.patch(
                    "raid_gui.ProfileStore",
                    return_value=ProfileStore(Path(tmp) / "profiles.json"),
                ):
                    app = RaidApp(root)
                w, h = root.minsize()
                root.geometry(f"{w}x{h}+0+0")
                app.tabs.select(app.rosters)
                app.raid_title.set("Night 1 (Tue) · Barrow Deeps (10) — Parse Night (edited)")
                app.raid_desc.set(
                    "10/10 seats · 2 tanks / 2 healers / 6 DPS · 3 melee / 3 ranged · 500 buff points\nMedian parse avg 88.2 · 10/10 known · 8,800 parse points"
                )
                root.update_idletasks()
                root.update()
                root.update_idletasks()
                self.assertTrue(app.summary_compact.winfo_ismapped())
                self.assertGreaterEqual(app.party_tree.winfo_height(), 85)
        finally:
            root.destroy()

    def test_all_pages_and_dialogs_at_small_window_sizes(self):
        """Real Tk geometry checks, including every custom modal and nested tab."""
        try:
            import tkinter as tk
            from tkinter import ttk

            from player_profiles_ui import ProfilesDialog
            from player_relationships_ui import RelationshipsDialog
            from raid_attendance_ui import AttendanceDialog
            from raid_discord_ui import DiscordExportDialog
            from raid_editor_ui import RosterEditorDialog
            from raid_gui import RaidApp
            from raid_helper_draft_ui import RaidHelperDraftDialog
            from raid_team_ui import TeamDialog
            from raid_visual_editor_ui import VisualRosterEditorDialog
        except ImportError as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"No graphical display: {e}")

        def settle():
            root.update_idletasks()
            root.update()
            root.update_idletasks()

        def descendants(w):
            for child in w.winfo_children():
                yield child
                yield from descendants(child)

        def check_visible(w, within):
            self.assertTrue(w.winfo_ismapped(), str(w))
            self.assertGreater(w.winfo_width(), 5, str(w))
            self.assertGreater(w.winfo_height(), 5, str(w))
            self.assertGreaterEqual(w.winfo_rootx(), within.winfo_rootx() - 1, str(w))
            self.assertGreaterEqual(w.winfo_rooty(), within.winfo_rooty() - 1, str(w))
            self.assertLessEqual(
                w.winfo_rootx() + w.winfo_width(),
                within.winfo_rootx() + within.winfo_width() + 1,
                str(w),
            )
            self.assertLessEqual(
                w.winfo_rooty() + w.winfo_height(),
                within.winfo_rooty() + within.winfo_height() + 1,
                str(w),
            )

        def at_minimum(w):
            x, y = w.minsize()
            w.geometry(f"{x}x{y}+0+0")
            settle()

        def check_buttons(w, labels):
            for label in labels:
                matches = [
                    b
                    for b in descendants(w)
                    if isinstance(b, ttk.Button) and b.cget("text") == label
                ]
                self.assertTrue(matches, label)
                for b in matches:
                    check_visible(b, w)
                    self.assertGreaterEqual(b.winfo_height(), b.winfo_reqheight() - 1, label)

        def check_forms(w):
            for holder in (
                x for x in descendants(w) if hasattr(x, "viewport") and hasattr(x, "form")
            ):
                check_visible(holder.viewport, w)
                canvas = holder.viewport
                for view in (canvas.yview, canvas.xview):
                    view("moveto", 1)
                    settle()
                    self.assertAlmostEqual(view()[1], 1.0, places=2)
                    view("moveto", 0)
                    settle()

        callback_errors = []
        root.report_callback_exception = lambda *error: callback_errors.append(error)
        try:
            root.tk.call("tk", "scaling", 1.5)
            with tempfile.TemporaryDirectory() as directory:
                store = ProfileStore(Path(directory) / "profiles.json")
                with mock.patch("raid_gui.ProfileStore", return_value=store):
                    app = RaidApp(root)
                self.assertEqual(
                    {t: b.cget("text") for t, b in app.calculate_buttons.items()},
                    {"10": "1 additional Barrow", "20": "1 additional Hyjal"},
                )
                with (
                    mock.patch.object(app, "can_calculate", return_value=True),
                    mock.patch.object(app, "launch_worker") as launch,
                ):
                    app.last_successful_request = {}
                    app.result = dict(planning_rows=[], rosters=[])
                    app.update_calculate_button()
                    for raid_type, button in app.calculate_buttons.items():
                        button.invoke()
                        self.assertEqual(launch.call_args.args[0]["raid_type"], raid_type)
                app.result = app.last_successful_request = None
                app.update_calculate_button()
                self.assertFalse(hasattr(app, "explain_button"))
                rotation_check = next(
                    w
                    for w in descendants(app.setup)
                    if isinstance(w, ttk.Checkbutton) and w.cget("text") == "Use bench rotation"
                )
                self.assertFalse(app.bench_rotation_enabled.get())
                rotation_check.invoke()
                self.assertTrue(app.bench_rotation_enabled.get())
                rotation_check.invoke()
                self.assertFalse(app.bench_rotation_enabled.get())
                at_minimum(root)
                self.assertTrue(app.summary_compact.winfo_ismapped())
                self.assertFalse(app.summary_cards.winfo_ismapped())
                self.assertEqual(
                    [app.tabs.tab(t, "text") for t in app.tabs.tabs()],
                    ["Setup", "Raid rosters", "Player Management", "Settings"],
                )
                for tab, display in (
                    (app.setup, app.setup_scroll.viewport),
                    (app.player_management, app.management_scroll.viewport),
                    (app.settings, app.settings_scroll.viewport),
                ):
                    app.tabs.select(tab)
                    settle()
                    check_visible(display, root)
                    check_forms(tab)
                app.tabs.select(app.player_management)
                settle()
                management_labels = [
                    "Player profiles…",
                    "Warcraft Logs parses…",
                    "Player relationships…",
                    "Attendance history…",
                ]
                # The launch buttons must fit without scrolling, including
                # inside the actual canvas viewport (not merely the root).
                app.management_scroll.viewport.yview_moveto(0)
                settle()
                check_buttons(app.management_scroll.viewport, management_labels)
                self.assertFalse(
                    any(
                        isinstance(b, ttk.Button) and b.cget("text") in management_labels
                        for b in descendants(app.setup)
                    )
                )
                app.tabs.select(app.rosters)
                settle()
                check_buttons(
                    root,
                    [
                        "Player schedule…",
                        "Signup warnings…",
                        "Full report…",
                        "Discord export…",
                        "Edit raid rosters…",
                        "Team rosters…",
                    ],
                )
                self.assertTrue(all(b.instate(["disabled"]) for b in app.result_buttons))
                for tab, display in zip(
                    app.raid_tabs.tabs(),
                    (app.party_tree, app.party_buffs, app.effect_tree),
                ):
                    app.raid_tabs.select(tab)
                    settle()
                    check_visible(display, root)
                    # Header-only or one-row slivers are not usable.
                    self.assertGreaterEqual(display.winfo_height(), 85, str(display))
                root.geometry("1100x780+0+0")
                settle()
                self.assertTrue(app.summary_cards.winfo_ismapped())
                self.assertFalse(app.summary_compact.winfo_ismapped())
                at_minimum(root)
                roles = [
                    ("tank", "warrior", "protection"),
                    ("tank", "druid", "feral"),
                    ("healer", "priest", "holy"),
                    ("healer", "shaman", "restoration"),
                ] + [("dps", "mage", "fire")] * 6
                rows = [row(i, r, cl, s, n1_10="yes") for i, (r, cl, s) in enumerate(roles)]
                members = [
                    dict(
                        player_id=str(i),
                        name=f"P{i}",
                        role=r,
                        cls=cl,
                        spec=s,
                        offspec=False,
                    )
                    for i, (r, cl, s) in enumerate(roles)
                ]
                raid = dict(
                    night_key="n1",
                    night="Tuesday",
                    name="Barrow Deeps",
                    raid_type="10",
                    run=1,
                    size=10,
                    cancelled=False,
                    roles={"tank": 2, "healer": 2, "dps": 6},
                    mix={"melee": 0, "ranged": 6},
                    shortages={},
                    score=120,
                    effects=[],
                    members=members,
                    groups=[
                        dict(number=1, members=members[:5], buffs=[]),
                        dict(number=2, members=members[5:], buffs=[]),
                    ],
                )
                # Hold a completed roster snapshot for the dialogs; no live API calls.
                app.result = dict(
                    rosters=[raid],
                    planning_rows=rows,
                    profile_source="raid-helper",
                    players=[],
                    metrics=dict(
                        raids=1,
                        filled=10,
                        capacity=10,
                        placed=10,
                        eligible=10,
                        both=0,
                        both_possible=0,
                    ),
                )
                app.last_successful_request = dict(config=config(), cross_role=True)
                store.observe(
                    [dict(r, profile_id_stable="yes") for r in rows],
                    "raid-helper",
                    app.cfg["nights"],
                    app.cfg["raids"],
                )
                app.render()
                settle()
                app.raid_tabs.select(0)
                settle()
                self.assertEqual(len(app.party_tree.get_children()), 10)
                check_visible(app.party_tree, root)
                self.assertGreaterEqual(app.party_tree.winfo_height(), 85)
                for name, display, labels in (
                    ("players", app.player_tree, ["Close"]),
                    ("signup_warnings", app.signup_warning_text, ["Close"]),
                    (
                        "report",
                        app.report_text,
                        ["Save text report…", "Copy report", "Close"],
                    ),
                    (
                        "comparison",
                        app.comparison_text,
                        [
                            "Save current as baseline",
                            "Clear baseline",
                            "Copy comparison",
                            "Close",
                        ],
                    ),
                ):
                    win = app.result_windows[name]
                    self.assertFalse(win.winfo_ismapped())
                    app.open_result_window(name)
                    at_minimum(win)
                    check_visible(display, win)
                    check_buttons(win, labels)
                    win.withdraw()
                    settle()
                    self.assertFalse(win.winfo_ismapped())
                for cls, labels in (
                    (ProfilesDialog, ["Save profile", "Close"]),
                    (AttendanceDialog, ["‹ Older", "Newer ›", "Refresh", "Close"]),
                    (
                        RelationshipsDialog,
                        ["Add / replace", "Remove selected", "Close"],
                    ),
                    (
                        VisualRosterEditorDialog,
                        [
                            "Maximize window",
                            "−",
                            "100%",
                            "+",
                            "Undo",
                            "Reset draft",
                            "Apply changes",
                            "Save proposal…",
                            "Discard / close",
                        ],
                    ),
                    (
                        RosterEditorDialog,
                        [
                            "Undo",
                            "Reset draft",
                            "Apply changes",
                            "Save proposal…",
                            "Discard / close",
                        ],
                    ),
                    (
                        TeamDialog,
                        [
                            "Save current schedule…",
                            "Load as schedule",
                            "Mark as final",
                            "Clear final",
                            "Refresh",
                            "Settings…",
                            "Close",
                        ],
                    ),
                    (
                        DiscordExportDialog,
                        [
                            "Copy message",
                            "Copy image",
                            "Save image…",
                            "Save all images…",
                            "Close",
                        ],
                    ),
                ):
                    dialog = cls(app)
                    w = dialog.window
                    with self.subTest(dialog=cls.__name__):
                        at_minimum(w)
                        check_buttons(w, labels)
                        check_forms(w)
                        if isinstance(dialog, ProfilesDialog):
                            p = store.data["raid-helper"]["0"]
                            store.update(
                                "raid-helper",
                                "0",
                                label=p["label"],
                                rank="DormantRank",
                                notes=p["notes"],
                                confirmed=p["confirmed"],
                            )
                            self.assertNotIn("Rank", dialog.tree["columns"])
                            self.assertFalse(hasattr(dialog, "rank"))
                            dialog.search.set("DormantRank")
                            settle()
                            self.assertFalse(dialog.tree.get_children())
                            dialog.search.set("")
                            dialog.refresh(choose=("raid-helper", "0"))
                            settle()
                            dialog.select()
                            dialog.label.set("Test tank")
                            dialog.low_priority.set(True)
                            dialog.save()
                            self.assertEqual(store.data["raid-helper"]["0"]["label"], "Test tank")
                            self.assertTrue(store.data["raid-helper"]["0"]["low_priority"])
                            self.assertEqual(store.data["raid-helper"]["0"]["rank"], "DormantRank")
                        if isinstance(dialog, DiscordExportDialog):
                            check_visible(dialog.image_canvas, w)
                            draft = RaidHelperDraftDialog(w, app.result)
                            at_minimum(draft.window)
                            check_buttons(
                                draft.window,
                                [
                                    "Publish Confirm / Cancel",
                                    "Back to export",
                                ],
                            )
                            self.assertFalse(draft.check_btn.winfo_ismapped())
                            self.assertFalse(draft.sync_btn.winfo_ismapped())
                            self.assertFalse(draft.save_btn.winfo_ismapped())
                            self.assertFalse(draft.open_btn.winfo_ismapped())
                            self.assertTrue(draft.save_btn.instate(["disabled"]))
                            self.assertTrue(draft.open_btn.instate(["disabled"]))
                            check_visible(draft.preview, draft.window)
                            draft.close()
                        if isinstance(dialog, (VisualRosterEditorDialog, RosterEditorDialog)):
                            if isinstance(dialog, VisualRosterEditorDialog):
                                check_visible(dialog.canvas, w)
                                dialog.node = (("n1", "10", 0), "4")
                                dialog.selection()
                            else:
                                check_visible(dialog.tree, w)
                                key = next(
                                    k
                                    for k, v in dialog.nodes.items()
                                    if v == (("n1", "10", 0), "4")
                                )
                                dialog.tree.selection_set(key)
                                settle()
                            dialog.pick_destination()
                            settle()
                            picker = next(
                                x for x in w.winfo_children() if isinstance(x, tk.Toplevel)
                            )
                            at_minimum(picker)
                            check_buttons(picker, ["Move / swap", "Cancel"])
                            picker.destroy()
                    w.destroy()
                for action, labels in ((app.add_recruit, ["Add PUG", "Cancel"]),):
                    action()
                    settle()
                    w = next(
                        x
                        for x in root.winfo_children()
                        if isinstance(x, tk.Toplevel) and x.winfo_ismapped()
                    )
                    at_minimum(w)
                    check_buttons(w, labels)
                    check_forms(w)
                    w.destroy()
            self.assertFalse(callback_errors, callback_errors)
        finally:
            root.destroy()


class LockoutOverride(unittest.TestCase):
    def setup_editor(self, second_sunday=False):
        c = config()
        base = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] + [("dps", "mage", "fire")] * 6
        rows = []
        rosters = []
        for group, n, raid_run in [(0, "n1", 1), (1, "n2", 1)] + (
            [(2, "n2", 2)] if second_sunday else []
        ):
            members = []
            for i, (r, cl, s) in enumerate(base):
                pid = group * 10 + i
                marks = {n + "_10": "yes"}
                if pid == 14:
                    marks["n1_10"] = "yes"
                rows.append(row(pid, r, cl, s, **marks))
                members.append(dict(player_id=str(pid), role=r))
            rosters.append(
                dict(
                    night_key=n,
                    raid_type="10",
                    run=raid_run,
                    size=10,
                    cancelled=False,
                    groups=[
                        dict(number=1, members=members[:5]),
                        dict(number=2, members=members[5:]),
                    ],
                )
            )
        ed = RosterEditor(
            dict(rosters=rosters, planning_rows=rows), dict(config=c, cross_role=True)
        )
        rid = ed.by_type["10"][0]
        return ed, ("n1", None, None), ("n1", rid, 0), ("n2", rid, 0)

    def test_decline_confirm_and_undo_cross_night_lockout(self):
        from raid_editor import AssignmentConflict
        from raid_editor_ui import move_with_confirmation

        ed, bench, tue, sun = self.setup_editor()
        original = {k: list(v) for k, v in ed.layout.items()}
        self.assertIn("14", dict(ed.bench_groups("n1"))["Lockout conflict"])
        with self.assertRaises(AssignmentConflict) as conflict:
            ed.move("14", bench, tue, "4")
        self.assertIn("same raid-type lockout", str(conflict.exception))
        self.assertIn("bench", str(conflict.exception))
        self.assertEqual(ed.layout, original)
        self.assertFalse(ed.history)
        with mock.patch("raid_editor_ui.messagebox.askyesnocancel", return_value=None):
            self.assertFalse(move_with_confirmation(ed, (bench, "14"), (tue, "4"), mock.Mock()))
        self.assertEqual(ed.layout, original)
        with mock.patch("raid_editor_ui.messagebox.askyesnocancel", return_value=True) as ask:
            self.assertTrue(move_with_confirmation(ed, (bench, "14"), (tue, "4"), mock.Mock()))
        ask.assert_called_once()
        self.assertIn(("14", "dps"), ed.layout[tue])
        self.assertNotIn(("14", "dps"), ed.layout[sun])
        self.assertIn("14", ed.bench("n2"))
        self.assertIn("4", ed.bench("n1"))
        self.assertIn("14", dict(ed.bench_groups("n2"))["Lockout conflict"])
        self.assertIn("4", dict(ed.bench_groups("n1"))["10-man only"])
        ed.validate(ed.layout)
        self.assertEqual(len(ed.history), 1)
        ed.undo()
        self.assertEqual(ed.layout, original)
        self.assertIn("14", dict(ed.bench_groups("n1"))["Lockout conflict"])
        # Lockout approval never grants an unsigned raid.
        with self.assertRaisesRegex(ValueError, "did not sign up"):
            ed.move("0", tue, sun, "10", resolve_conflicts=True)
        self.assertEqual(ed.layout, original)

    def test_conflict_can_create_repairable_unfilled_earlier_raid(self):
        ed, bench, tue, sun = self.setup_editor(second_sunday=True)
        with self.assertRaisesRegex(ValueError, "Earlier 10-man"):
            ed.move("14", bench, tue, "4", resolve_conflicts=True)
        ed.move("14", bench, tue, "4", resolve_conflicts=True, allow_rule_break=True)
        self.assertEqual(len(ed.layout[sun]), 4)
        self.assertTrue(any("Earlier 10-man" in w for w in ed.current["warnings"]))
        with self.assertRaisesRegex(ValueError, "Earlier 10-man|Incomplete roster"):
            ed.result()
        ed.undo()
        self.assertFalse(ed.current["structural_warnings"])

    def test_cross_night_swap_resolves_both_same_night_conflicts(self):
        from raid_editor import AssignmentConflict

        c = config()
        rows = {}
        rosters = []
        for n, t in (("n1", "10"), ("n2", "10"), ("n1", "20"), ("n2", "20")):
            roles = [
                ("tank", "warrior", "protection"),
                ("tank", "druid", "feral"),
                ("healer", "priest", "holy"),
                ("healer", "shaman", "restoration"),
            ]
            if t == "20":
                roles += [
                    ("healer", "priest", "holy"),
                    ("healer", "druid", "restoration"),
                ]
            roles += [("dps", "mage", "fire")] * (int(t) - len(roles))
            members = []
            for i, (r, cl, s) in enumerate(roles):
                pid = f"{n}-{t}-{i}"
                if r == "dps" and i == int(t) - 1:
                    pid = "A" if (n, t) in (("n1", "10"), ("n2", "20")) else "B"
                if pid not in rows:
                    rows[pid] = row(pid, r, cl, s)
                rows[pid][f"{n}_{t}"] = "yes"
                members.append(dict(player_id=pid, role=r))
            rosters.append(
                dict(
                    night_key=n,
                    raid_type=t,
                    run=1,
                    size=int(t),
                    cancelled=False,
                    groups=[
                        dict(number=j // 5 + 1, members=members[j : j + 5])
                        for j in range(0, int(t), 5)
                    ],
                )
            )
        # Both players must explicitly sign up for the desired swapped raid.
        rows["A"]["n2_10"] = "yes"
        rows["B"]["n1_10"] = "yes"
        ed = RosterEditor(
            dict(rosters=rosters, planning_rows=list(rows.values())),
            dict(config=c, cross_role=True),
        )
        rid = ed.by_type["10"][0]
        a = ("n1", rid, 1)
        b = ("n2", rid, 1)
        with self.assertRaises(AssignmentConflict) as e:
            ed.move("A", a, b, "B")
        self.assertEqual(len(e.exception.conflicts), 2)
        self.assertTrue(all(not entry[4] for entry in e.exception.conflicts))
        ed.move("A", a, b, "B", resolve_conflicts=True)
        self.assertIn(("A", "dps"), ed.layout[b])
        self.assertIn(("B", "dps"), ed.layout[a])
        self.assertEqual(sum(p == "A" for group in ed.layout.values() for p, r in group), 1)
        self.assertEqual(sum(p == "B" for group in ed.layout.values() for p, r in group), 1)
        self.assertNotIn("A", ed.bench("n2"))
        self.assertNotIn("B", ed.bench("n1"))
        ed.validate(ed.layout)

    def test_icons_use_actual_assigned_role_and_spec(self):
        from raid_visual_editor_ui import draw_role_icon, role_icon_kind

        c = config()
        roles = [
            ("tank", "warrior", "protection"),
            ("healer", "shaman", "restoration"),
            ("healer", "druid", "restoration"),
            ("dps", "hunter", "survival"),
            ("dps", "hunter", "marksmanship"),
            ("dps", "rogue", "combat"),
            ("dps", "hunter", "beast mastery"),
            ("dps", "mage", "fire"),
            ("dps", "priest", "shadow"),
        ]
        players = rb.players_from_rows(
            [row(i, r, cl, s, n1_10="yes") for i, (r, cl, s) in enumerate(roles)],
            c["nights"],
            c["raids"],
        )
        self.assertEqual(
            [role_icon_kind(p) for p in players],
            [
                "tank",
                "healer",
                "healer",
                "melee",
                "hunter",
                "melee",
                "hunter",
                "caster",
                "caster",
            ],
        )
        self.assertEqual(role_icon_kind(players[0], "dps"), "melee")
        self.assertEqual(role_icon_kind(players[1], "dps"), "caster")
        self.assertEqual(role_icon_kind(players[2], "dps"), "caster")
        self.assertEqual(players[4].dps_style("dps"), "ranged")
        self.assertEqual(players[7].dps_style("dps"), "ranged")
        for kind in ("tank", "healer", "hunter", "caster", "melee", "unknown"):
            canvas = mock.Mock()
            draw_role_icon(canvas, 20, 20, kind)
            self.assertTrue(canvas.method_calls)


class EditorApplyConfirmation(unittest.TestCase):
    def test_confirmation_threshold_and_decline(self):
        from raid_editor_ui import RosterEditorDialog
        from raid_visual_editor_ui import VisualRosterEditorDialog

        self.assertIs(VisualRosterEditorDialog.apply, RosterEditorDialog.apply)
        for delta, approved in (
            (-41, True),
            (-40, True),
            (-40, False),
            (-39, False),
            (-1, False),
            (0, False),
            (40, False),
            (100, False),
        ):
            with self.subTest(delta=delta, approved=approved):
                dialog = mock.Mock(base=None)
                dialog.editor.baseline = {"score": 1000}
                dialog.editor.apply_problems.return_value = []
                dialog.editor.current = {"score": 1000 + delta}
                original = dialog.app.result
                with mock.patch("raid_editor_ui.messagebox.askyesno", return_value=approved) as ask:
                    RosterEditorDialog.apply(dialog)
                self.assertEqual(ask.call_count, int(delta <= -40))
                if delta <= -40 and not approved:
                    self.assertIs(dialog.app.result, original)
                    dialog.window.destroy.assert_not_called()
                    dialog.app.render.assert_not_called()
                else:
                    self.assertIs(dialog.app.result, dialog.editor.result.return_value)
                    dialog.window.destroy.assert_called_once()
                    dialog.app.render.assert_called_once()

    def test_impossible_roster_still_blocked(self):
        from raid_editor_ui import RosterEditorDialog

        dialog = mock.Mock()
        dialog.editor.baseline = {"score": 1000}
        dialog.editor.apply_problems.return_value = []
        dialog.editor.current = {"score": 999}
        dialog.editor.result.side_effect = ValueError("Incomplete roster")
        original = dialog.app.result
        with (
            mock.patch("raid_editor_ui.messagebox.askyesno") as ask,
            mock.patch("raid_editor_ui.messagebox.showwarning") as warning,
        ):
            RosterEditorDialog.apply(dialog)
        warning.assert_called_once()
        ask.assert_not_called()
        self.assertIs(dialog.app.result, original)
        dialog.window.destroy.assert_not_called()


class BenchAvailability(unittest.TestCase):
    def make_editor(self, large_size=20, lockouts=False):
        c = config()
        c["raids"]["20"]["size"] = large_size
        roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] + [("dps", "mage", "fire")] * 6
        rows = [row(i, r, cl, s, n1_10="yes") for i, (r, cl, s) in enumerate(roles)]
        rows[5]["n1_20"] = "yes"
        rows += [
            row("A", "dps", "mage", "fire", n1_10="yes", n1_20="absent", n2_20="yes"),
            row("B", "dps", "mage", "fire", n1_20="yes", n2_10="yes"),
            row(
                "C",
                "dps",
                "mage",
                "fire",
                n1_10="yes",
                n1_20="yes",
                n1_20_status="tentative",
            ),
            row("D", "dps", "mage", "fire", n2_10="yes", n2_20="yes"),
        ]
        members = [dict(player_id=str(i), role=r) for i, (r, _, _) in enumerate(roles)]
        roster = dict(
            night_key="n1",
            raid_type="10",
            run=1,
            size=10,
            cancelled=False,
            groups=[
                dict(number=1, members=members[:5]),
                dict(number=2, members=members[5:]),
            ],
        )
        rosters = [roster]
        if lockouts:
            rows[5].update(n2_10="yes", n2_20="yes")
            for pid in ("A", "C"):
                next(r for r in rows if r["player"] == pid)["n2_10"] = "yes"
            rows.append(row("X", "dps", "mage", "fire", n1_10="yes", n1_20="yes", n2_20="yes"))
            rows.append(row("Y", "dps", "mage", "fire", n1_10="yes", n1_20="yes"))
            for raid_type, existing, needed in (
                ("10", ["A", "B", "C"], roles[:7]),
                (
                    "20",
                    ["X"],
                    roles[:4]
                    + [
                        ("healer", "druid", "restoration"),
                        ("healer", "paladin", "holy"),
                    ]
                    + [("dps", "mage", "fire")] * (large_size - 7),
                ),
            ):
                members = [dict(player_id=pid, role="dps") for pid in existing]
                for i, (role, cls, spec) in enumerate(needed):
                    pid = f"sun{raid_type}-{i}"
                    rows.append(row(pid, role, cls, spec, **{f"n2_{raid_type}": "yes"}))
                    members.append(dict(player_id=pid, role=role))
                rosters.append(
                    dict(
                        night_key="n2",
                        raid_type=raid_type,
                        run=1,
                        size=int(c["raids"][raid_type]["size"]),
                        cancelled=False,
                        groups=[
                            dict(number=i // 5 + 1, members=members[i : i + 5])
                            for i in range(0, len(members), 5)
                        ],
                    )
                )
        return RosterEditor(
            dict(rosters=rosters, planning_rows=rows), dict(config=c, cross_role=True)
        )

    def test_nightly_categories_and_automatic_regrouping(self):
        ed = self.make_editor()
        self.assertEqual(
            ed.bench_groups("n1"),
            [
                ("10-man only", ["A"]),
                ("20-man only", ["B"]),
                ("Both raid sizes", ["C"]),
            ],
        )
        self.assertEqual(
            ed.bench_groups("n2"),
            [
                ("10-man only", ["B"]),
                ("20-man only", ["A"]),
                ("Both raid sizes", ["D"]),
            ],
        )
        bench = ("n1", None, None)
        party = ("n1", "10", 1)
        with self.assertRaisesRegex(ValueError, "did not sign up"):
            ed.move("B", bench, party, "5")
        ed.move("A", bench, party, "5")
        self.assertEqual(
            dict(ed.bench_groups("n1")),
            {"10-man only": [], "20-man only": ["B"], "Both raid sizes": ["5", "C"]},
        )
        ed.undo()
        self.assertEqual(dict(ed.bench_groups("n1"))["10-man only"], ["A"])
        self.assertEqual(dict(self.make_editor(25).bench_groups("n1"))["25-man only"], ["B"])

    def test_unsigned_move_requires_confirmation_and_persists_only_in_edited_roster(
        self,
    ):
        from raid_editor import RosterEditor, UnsignedAssignment
        from raid_editor_ui import move_with_confirmation

        ed = self.make_editor()
        original_rows = ed.original["planning_rows"]
        next(r for r in original_rows if r["player"] == "B")["n1_20_spec"] = "frost"
        ed = RosterEditor(ed.original, ed.request)
        bench, party = ("n1", None, None), ("n1", "10", 1)
        original = {k: list(v) for k, v in ed.layout.items()}
        original_points = ed.current["points"]["confirmed_signup"]
        with self.assertRaises(UnsignedAssignment) as e:
            ed.move("B", bench, party, "5")
        self.assertIn("did not sign up", str(e.exception))
        self.assertIn("Mage / Frost", str(e.exception))
        with mock.patch("raid_editor_ui.messagebox.askyesno", return_value=False):
            self.assertFalse(move_with_confirmation(ed, (bench, "B"), (party, "5"), mock.Mock()))
        self.assertEqual(ed.layout, original)
        self.assertFalse(ed.history)
        with mock.patch("raid_editor_ui.messagebox.askyesno", return_value=True) as ask:
            self.assertTrue(move_with_confirmation(ed, (bench, "B"), (party, "5"), mock.Mock()))
        ask.assert_called_once()
        self.assertIn(("B", "dps"), ed.layout[party])
        self.assertEqual(ed.profile("B", party).spec, "frost")
        self.assertNotIn(("n1", "10"), ed.by_id["B"].avail)
        self.assertEqual(ed.rows, original_rows)
        self.assertLess(ed.current["points"]["confirmed_signup"], original_points)
        self.assertTrue(any("did not sign up" in w for w in ed.current["warnings"]))
        edited = ed.result()
        self.assertEqual(edited["manual_unsigned_overrides"], [("B", "n1", "10")])
        player = next(p for r in edited["rosters"] for p in r["members"] if p["player_id"] == "B")
        self.assertEqual((player["signup_status"], player["spec"]), ("unsigned", "Frost"))
        self.assertEqual(edited["planning_rows"], original_rows)
        reopened = RosterEditor(edited, ed.request)
        self.assertIn(("B", "dps"), reopened.layout[party])
        self.assertEqual(reopened.profile("B", party).spec, "frost")
        reopened.move("5", bench, party, "B")
        self.assertFalse(reopened.unsigned_assignments(reopened.layout))
        self.assertFalse(reopened.result()["manual_unsigned_warnings"])
        reopened.reset()
        self.assertIn(("B", "dps"), reopened.layout[party])
        ed.undo()
        self.assertEqual(ed.layout, original)
        self.assertFalse(ed.unsigned_assignments(ed.layout))

    def test_unsigned_and_lockout_confirmations_are_independent(self):
        from raid_editor_ui import move_with_confirmation

        ed = self.make_editor(lockouts=True)
        bench, party = ("n1", None, None), ("n1", "10", 1)
        original = {k: list(v) for k, v in ed.layout.items()}
        unsigned = mock.patch("raid_editor_ui.messagebox.askyesno", return_value=True)
        lockout = "raid_editor_ui.messagebox.askyesnocancel"
        with unsigned as first, mock.patch(lockout, return_value=None) as second:
            self.assertFalse(move_with_confirmation(ed, (bench, "B"), (party, "5"), mock.Mock()))
        self.assertEqual((first.call_count, second.call_count), (1, 1))
        self.assertEqual(ed.layout, original)
        self.assertFalse(ed.history)
        with unsigned as first, mock.patch(lockout, return_value=True) as second:
            self.assertTrue(move_with_confirmation(ed, (bench, "B"), (party, "5"), mock.Mock()))
        self.assertEqual((first.call_count, second.call_count), (1, 1))
        self.assertIn(("B", "dps"), ed.layout[party])
        self.assertEqual(sum(p == "B" for members in ed.layout.values() for p, _ in members), 1)
        ed.undo()
        self.assertEqual(ed.layout, original)

    def test_other_night_lockouts_and_automatic_updates(self):
        from raid_editor import AssignmentConflict

        ed = self.make_editor(lockouts=True)
        tue = ("n1", None, None)
        sun = ("n2", None, None)
        self.assertEqual(
            dict(ed.bench_groups("n1")),
            {
                "10-man only": ["X"],
                "20-man only": ["B", "C"],
                "Both raid sizes": ["Y"],
                "Lockout conflict": ["A"],
            },
        )
        self.assertIn("5", dict(ed.bench_groups("n2"))["20-man only"])
        self.assertNotIn("5", dict(ed.bench_groups("n2"))["Both raid sizes"])
        self.assertEqual(ed.bench_eligibility("C", "n1"), ({"20"}, {"10"}))
        self.assertEqual(ed.bench_eligibility("X", "n1"), ({"10"}, {"20"}))
        self.assertEqual(ed.bench_eligibility("A", "n1"), (set(), {"10"}))
        self.assertIn("10-man", ed.bench_lockout_text("C", "n1"))
        # An override can still be requested even though the player is
        # categorized as 20-man only. Declining leaves the category intact.
        with self.assertRaises(AssignmentConflict):
            ed.move("C", tue, ("n1", "10", 1), "5")
        self.assertIn("C", dict(ed.bench_groups("n1"))["20-man only"])
        ed.move("C", tue, ("n1", "10", 1), "5", resolve_conflicts=True)
        self.assertIn("C", dict(ed.bench_groups("n2"))["Lockout conflict"])
        self.assertIn("5", dict(ed.bench_groups("n2"))["Both raid sizes"])
        ed.undo()
        self.assertIn("C", dict(ed.bench_groups("n1"))["20-man only"])
        self.assertIn("5", dict(ed.bench_groups("n2"))["20-man only"])
        ed.move("C", ("n2", "10", 0), sun)
        self.assertIn("C", dict(ed.bench_groups("n1"))["Both raid sizes"])
        ed.reset()
        self.assertIn("C", dict(ed.bench_groups("n1"))["20-man only"])

    def test_visual_locked_section_not_counted_as_available(self):
        from types import SimpleNamespace

        from raid_visual_editor_ui import VisualRosterEditorDialog

        ed = self.make_editor(lockouts=True)
        canvas = mock.Mock()
        canvas.winfo_width.return_value = 1000
        dialog = SimpleNamespace(
            canvas=canvas,
            editor=ed,
            text=mock.Mock(),
            card=mock.Mock(),
            targets=[],
            names=mock.Mock(measure=mock.Mock(return_value=120)),
            details=None,
        )
        VisualRosterEditorDialog.paint_bench(dialog, "n1", 0)
        labels = [call.args[2] for call in dialog.text.call_args_list]
        self.assertIn("Bench · 4 available · 1 locked", labels)
        self.assertIn("Lockout conflict · 1", labels)
        self.assertEqual(
            Counter(call.args[3] for call in dialog.card.call_args_list),
            Counter(["A", "B", "C", "X", "Y"]),
        )

    def test_visual_bench_panels_and_drop_targets(self):
        from types import SimpleNamespace

        from raid_visual_editor_ui import VisualRosterEditorDialog, hit_target

        ed = self.make_editor()
        for width, row_count in ((1000, 1), (550, 2), (400, 2)):
            with self.subTest(width=width):
                canvas = mock.Mock()
                canvas.winfo_width.return_value = width
                dialog = SimpleNamespace(
                    canvas=canvas,
                    editor=ed,
                    text=mock.Mock(),
                    card=mock.Mock(),
                    targets=[],
                    names=mock.Mock(measure=mock.Mock(return_value=120)),
                    details=None,
                )
                end = VisualRosterEditorDialog.paint_bench(dialog, "n1", 0)
                panels = [box for box, node in dialog.targets]
                self.assertEqual(len(panels), 3)
                self.assertEqual(len(set(b[1] for b in panels)), row_count)
                self.assertTrue(all(x2 - x1 == 194 and y2 - y1 == 85 for x1, y1, x2, y2 in panels))
                self.assertLessEqual(max(b[3] for b in panels), end)
                labels = [call.args[2] for call in dialog.text.call_args_list]
                self.assertIn("10-man only · 1", labels)
                self.assertIn("20-man only · 1", labels)
                self.assertIn("Both raid sizes · 1", labels)
                self.assertEqual(
                    [call.args[3] for call in dialog.card.call_args_list],
                    ["A", "B", "C"],
                )
                for x1, y1, _x2, _y2 in panels:
                    self.assertEqual(
                        hit_target(dialog.targets, x1 + 1, y1 + 1),
                        (("n1", None, None), None),
                    )

    def test_visual_bench_hides_empty_sections_and_packs_individual_borders(self):
        from types import SimpleNamespace

        from raid_visual_editor_ui import VisualRosterEditorDialog, hit_target

        def render(groups, width):
            canvas = mock.Mock()
            editor = mock.Mock()
            editor.bench_groups.return_value = groups
            dialog = SimpleNamespace(
                canvas=canvas,
                editor=editor,
                text=mock.Mock(),
                card=mock.Mock(),
                targets=[],
                names=mock.Mock(measure=mock.Mock(return_value=120)),
                details=None,
            )
            end = VisualRosterEditorDialog.paint_bench(dialog, "n1", 0, width=width)
            return dialog, end

        groups = [
            ("10-man only", ["A"]),
            ("20-man only", []),
            ("Both raid sizes", list("BCDEF")),
        ]
        dialog, end = render(groups, 600)
        self.assertEqual(len(dialog.targets), 2)
        self.assertEqual(
            [call.args[2] for call in dialog.text.call_args_list],
            ["Bench · 6 available", "10-man only · 1", "Both raid sizes · 5"],
        )
        first, second = [box for box, _ in dialog.targets]
        self.assertEqual((first[2] - first[0], first[3] - first[1]), (194, 85))
        self.assertEqual((second[2] - second[0], second[3] - second[1]), (554, 134))
        self.assertGreater(second[1], first[3])
        self.assertLessEqual(second[3], end)
        self.assertEqual([call.args[3] for call in dialog.card.call_args_list], list("ABCDEF"))
        dialog, _ = render([(label, []) for label, _ in groups], 600)
        self.assertEqual(
            [call.args[2] for call in dialog.text.call_args_list],
            ["Bench · 0 available", "Drop player here"],
        )
        self.assertEqual(len(dialog.targets), 1)
        box, node = dialog.targets[0]
        self.assertEqual(node, (("n1", None, None), None))
        self.assertEqual(hit_target(dialog.targets, box[0] + 1, box[1] + 1), node)
        dialog.card.assert_not_called()


class RunProgress(unittest.TestCase):
    def test_worker_launch_and_finish_show_and_hide_progress(self):
        from raid_gui import RaidApp

        app = mock.Mock()
        app.run_id = 0
        with (
            mock.patch("raid_gui.subprocess.Popen"),
            mock.patch("raid_gui.threading.Thread"),
        ):
            RaidApp.launch_worker(app, {})
        try:
            app.progress.grid.assert_called_once_with()
            app.progress.start.assert_called_once_with(12)
            self.assertTrue(app.running)
        finally:
            RaidApp.finish(app)
        app.progress.stop.assert_called_once_with()
        app.progress.grid_remove.assert_called_once_with()
        self.assertFalse(app.running)

    def test_failed_worker_launch_never_shows_progress(self):
        from raid_gui import RaidApp

        app = mock.Mock()
        app.running = False
        with (
            mock.patch("raid_gui.subprocess.Popen", side_effect=OSError("test")),
            mock.patch("raid_gui.messagebox.showerror"),
        ):
            RaidApp.launch_worker(app, {})
        app.progress.grid.assert_not_called()
        app.progress.start.assert_not_called()
        self.assertFalse(app.running)


class PortablePaths(unittest.TestCase):
    def test_config_path_prefers_organized_file_and_can_read_old_file(self):
        from raid_paths import config_file

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "config.json"
            old.write_text("old")
            self.assertEqual(config_file("config.json", root), old)
            new = root / "config" / "config.json"
            new.parent.mkdir()
            new.write_text("new")
            self.assertEqual(config_file("config.json", root), new)
            self.assertEqual(old.read_text(), "old")

    def test_legacy_profile_copied_once_and_newer_data_preserved(self):
        from raid_paths import migrate_local_file

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "player_profiles.json"
            store = ProfileStore(old)
            store.save()
            original = old.read_bytes()
            new = migrate_local_file(old.name, root)
            self.assertEqual(new, root / "data" / old.name)
            self.assertEqual(new.read_bytes(), original)
            self.assertEqual(ProfileStore(new).data, store.data)
            new.write_bytes(original + b" ")
            self.assertEqual(migrate_local_file(old.name, root).read_bytes(), original + b" ")
            self.assertEqual(old.read_bytes(), original)

    def test_credential_migration_requires_dev_marker(self):
        from raid_wcl import (
            CREDENTIALS_FILE,
            CREDENTIALS_TEST_MARKER,
            load_local_credentials,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / CREDENTIALS_FILE
            old.write_text(json.dumps(dict(client_id="example", client_secret="test")))
            (root / CREDENTIALS_TEST_MARKER).touch()
            self.assertEqual(load_local_credentials(root, {}), ("", "", ""))
            self.assertFalse((root / "data").exists())
            (root / "dev").mkdir()
            (root / "dev" / CREDENTIALS_TEST_MARKER).touch()
            self.assertEqual(load_local_credentials(root, {})[:2], ("example", "test"))
            self.assertEqual((root / "data" / CREDENTIALS_FILE).read_bytes(), old.read_bytes())


class WeeklyReset(unittest.TestCase):
    def test_release_and_legacy_gui_config_start_blank(self):
        from raid_gui import load_gui_config

        self.assertNotIn("events", config()["raid_helper"])
        with tempfile.TemporaryDirectory() as tmp:
            legacy = config()
            legacy["raid_helper"]["events"] = ["old-event"]
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(legacy))
            with mock.patch("raid_gui.ROOT", Path(tmp)):
                loaded = load_gui_config()
            self.assertEqual(loaded["weights"], legacy["weights"])
            self.assertEqual(json.loads(path.read_text()), legacy)

    def test_only_private_test_fixture_prefills_events(self):
        from raid_gui import load_gui_config, startup_event_refs

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = config()
            cfg["raid_helper"]["events"] = ["legacy-event"]
            (root / "config.json").write_text(json.dumps(cfg))
            (root / "dev").mkdir()
            fixture = root / "dev" / "dev_raid_events.json"
            refs = ["test-" + str(n) for n in range(4)]
            with mock.patch("raid_gui.ROOT", root):
                self.assertEqual(startup_event_refs(), [])
                load_gui_config()
                fixture.write_text(json.dumps(refs))
                self.assertEqual(startup_event_refs(), refs)
                fixture.unlink()
                self.assertEqual(startup_event_refs(), [])

    def test_reset_clears_week_preserves_settings_and_profiles(self):
        import queue

        from raid_gui import RaidApp

        app = mock.Mock()
        app.clear_events = lambda: RaidApp.clear_events(app)
        app.running = False
        app.result = {"rosters": ["old"], "warnings": ["old"]}
        app.roster_baseline = {"old": True}
        app.last_successful_request = {"events": ["old"]}
        app.pending_request = {"events": ["old"]}
        app.wcl_week_signups = ({"planning_rows": ["old"]}, {"events": ["old"]})
        app.wcl_loaded = {"planning_rows": ["old"]}
        app.last_error = "old error"
        app.started = 10
        app.cancelled = True
        app.run_id = 7
        app.messages = queue.Queue()
        app.messages.put((7, {"kind": "result"}))
        app.recruits = [{"name": "temporary"}]
        app.result_windows = {
            name: mock.Mock() for name in ("players", "signup_warnings", "report", "comparison")
        }
        app.cfg = config()
        before = json.dumps(app.cfg)
        app.metrics = {k: mock.Mock() for k in ("raids", "filled", "signed_up", "raid_counts")}
        for widget in (app.raid_tree, app.party_tree, app.effect_tree, app.player_tree):
            widget.get_children.return_value = ["old"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "player_profiles.json"
            store = ProfileStore(path)
            store.observe(
                [
                    row("one", "tank", "warrior", "protection", n1_10="yes"),
                    row("two", "dps", "mage", "fire", n1_10="yes"),
                ],
                "raid-helper",
                app.cfg["nights"],
                app.cfg["raids"],
            )
            store.set_relationship("raid-helper", "one", "two", "friend")
            store.update(
                "raid-helper",
                "one",
                label="",
                rank="",
                notes="",
                confirmed={},
                low_priority=True,
            )
            saved = path.read_bytes()
            app.profile_store = store
            with mock.patch("raid_gui.messagebox.askyesno", return_value=True):
                RaidApp.reset_raid_week(app)
            self.assertIs(app.profile_store, store)
            self.assertEqual(path.read_bytes(), saved)
            self.assertEqual(store.relationship_pairs("raid-helper")[0]["kind"], "friend")
            self.assertEqual(store.low_priority_ids("raid-helper"), ["one"])
        self.assertEqual(json.dumps(app.cfg), before)
        self.assertIsNone(app.result)
        self.assertIsNone(app.last_successful_request)
        self.assertIsNone(app.pending_request)
        self.assertIsNone(app.wcl_week_signups)
        self.assertIsNone(app.wcl_loaded)
        for win in app.result_windows.values():
            win.withdraw.assert_called_once()
        self.assertEqual(app.last_error, "")
        self.assertEqual(app.run_id, 8)
        self.assertTrue(app.messages.empty())
        self.assertEqual(app.recruits, [])
        app.refresh_recruits.assert_called_once()
        app.event_text.delete.assert_called_once_with("1.0", "end")
        for widget in (app.raid_tree, app.party_tree, app.effect_tree, app.player_tree):
            widget.delete.assert_called_once_with("old")
        for metric in app.metrics.values():
            metric.set.assert_called_once_with("—")
        app.warning_button.configure.assert_called_once_with(text="Signup warnings…")
        app.refresh_roster_toolbar.assert_called_once()
        app.update_result_buttons.assert_called_once()
        app.signup_warning_text.insert.assert_called_once_with(
            "1.0", "Build a raid schedule to review signup warnings."
        )
        app.report_text.insert.assert_called_once_with(
            "1.0", "Build a raid schedule to generate the complete report."
        )
        app.party_buffs.insert.assert_called_once_with("1.0", "")
        app.search.set.assert_called_once_with("")
        app.filter.set.assert_called_once_with("All players")
        app.timer.set.assert_called_once_with("00:00")
        app.progress.configure.assert_called_once_with(value=0)
        app.progress.grid_remove.assert_called_once_with()
        app.edit_button.configure.assert_called_once_with(state="disabled")
        app.discord_button.configure.assert_called_once_with(state="disabled")
        app.update_calculate_button.assert_called_once()
        self.assertIsNone(app.roster_baseline)
        self.assertFalse(RaidApp.can_calculate(app))
        self.assertFalse(hasattr(RaidApp, "can_explain"))
        app.tabs.select.assert_called_once_with(app.setup)

    def test_reset_running_or_declined_leaves_week_untouched(self):
        from raid_gui import RaidApp

        for running in (True, False):
            app = mock.Mock()
            app.running = running
            app.result = {"old": True}
            app.wcl_week_signups = ({"planning_rows": ["old"]}, {"events": ["old"]})
            with mock.patch("raid_gui.messagebox.askyesno", return_value=False) as confirm:
                RaidApp.reset_raid_week(app)
            self.assertEqual(confirm.call_count, 0 if running else 1)
            self.assertEqual(app.result, {"old": True})
            self.assertEqual(
                app.wcl_week_signups, ({"planning_rows": ["old"]}, {"events": ["old"]})
            )
            app.event_text.delete.assert_not_called()


class SharedSolver(unittest.TestCase):
    def test_worker_selection_and_platform_fallbacks(self):
        import raid_solver_settings as settings

        with mock.patch.object(settings, "available_cpu_count", return_value=4):
            self.assertEqual(settings.solver_worker_count({}), 4)
            self.assertEqual(settings.solver_worker_count({"num_workers": 0}), 4)
            self.assertEqual(settings.solver_worker_count({"num_workers": 2}), 2)
            self.assertEqual(settings.solver_worker_count({"num_workers": 32}), 4)
        with mock.patch.object(settings, "available_cpu_count", return_value=64):
            self.assertEqual(settings.solver_worker_count({}), 16)
            self.assertEqual(settings.solver_worker_count({"num_workers": 24}), 24)
        for invalid in (-1, True, "4", 2.5, None):
            with (
                self.subTest(invalid=invalid),
                self.assertRaisesRegex(ValueError, "num_workers"),
            ):
                settings.solver_worker_count({"num_workers": invalid})
        with mock.patch.object(settings.os, "process_cpu_count", return_value=6, create=True):
            self.assertEqual(settings.available_cpu_count(), 6)
        with (
            mock.patch.object(settings.os, "process_cpu_count", return_value=None, create=True),
            mock.patch.object(
                settings.os, "sched_getaffinity", return_value={0, 2, 4}, create=True
            ),
        ):
            self.assertEqual(settings.available_cpu_count(), 3)
        with (
            mock.patch.object(settings.os, "process_cpu_count", None, create=True),
            mock.patch.object(settings.os, "sched_getaffinity", side_effect=OSError, create=True),
            mock.patch.object(settings.os, "cpu_count", return_value=None),
        ):
            self.assertEqual(settings.available_cpu_count(), 1)

    def test_shared_passes_and_progress(self):
        c = config()
        c["solver"].update(num_workers=1, time_limit_seconds=5)
        c["solver"]["early_stop"]["enabled"] = False
        c["relationships"]["time_limit_seconds"] = 5
        roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] + [("dps", "mage", "fire")] * 6
        players = rb.players_from_rows(
            [row(i, r, cl, s, n1_10="yes") for i, (r, cl, s) in enumerate(roles)],
            c["nights"],
            c["raids"],
        )
        progress = []
        pairs = [dict(a="0", b="1", kind="friend")]
        result = rb.solve(
            players,
            c,
            [],
            [],
            pairs,
            on_progress=lambda **update: progress.append(update),
        )
        self.assertEqual([p["stage"] for p in progress], [1, 2, 3])
        self.assertEqual(
            [p["pass"] for p in result["solver_passes"]],
            ["Raids", "Parties", "Relationships"],
        )
        self.assertTrue(all(p["workers"] == 1 for p in result["solver_passes"]))
        self.assertEqual(len(result["slots"]["n1", "10"]), 10)
        c["relationships"]["enabled"] = False
        progress.clear()
        result = rb.solve(
            players,
            c,
            [],
            [],
            pairs,
            on_progress=lambda **update: progress.append(update),
        )
        self.assertEqual([p["stage"] for p in progress], [1, 2])
        self.assertEqual(len(result["solver_passes"]), 2)
        self.assertNotIn("relationship_summary", result)


class NativeRaidHelperPublishing(unittest.TestCase):
    def setUp(self):
        from raid_helper_publish import Publisher

        self.eid = "123456789012345678"
        self.channel = "123456789012345679"
        self.ids = ["123456789012345680", "123456789012345681", "123456789012345682"]
        players = [
            dict(name="Paladin", wow_class="Paladin", wow_spec="Protection", role="tank"),
            dict(name="Shaman", wow_class="Shaman", wow_spec="Restoration", role="healer"),
            dict(name="Mage", wow_class="Mage", wow_spec="Fire", role="dps"),
        ]
        self.draft = dict(
            source_event=dict(event_id=self.eid, channel_id=self.channel),
            groups=[
                dict(
                    position=1,
                    name="Group 1",
                    slots=[
                        dict(p, discord_user_id=uid, slot_number=i + 1)
                        for i, (uid, p) in enumerate(zip(self.ids, players))
                    ],
                )
            ],
        )
        self.event = dict(
            id=self.eid,
            channelId=self.channel,
            signUps=[
                dict(userId=uid, className="Signed", specName=spec)
                for uid, spec in zip(self.ids, ("Protection1", "Restoration1", "Fire"))
            ],
        )
        self.comp = dict(
            id=self.eid,
            groupCount=1,
            slotCount=5,
            groups=[dict(position=1, name="Group 1")],
            slots=[],
            classes=[
                dict(
                    name="Tank",
                    specs=[dict(name="Protection"), dict(name="Protection1")],
                ),
                dict(
                    name="Healer",
                    specs=[dict(name="Restoration"), dict(name="Restoration1")],
                ),
                dict(name="Ranged", specs=[dict(name="Fire")]),
            ],
        )
        self.calls = []
        self.strip_ids = False
        self.publisher = Publisher(self.request)

    def request(self, method, path, body=None, key=None):
        import copy

        self.calls.append((method, path, copy.deepcopy(body), key))
        if method == "GET":
            return copy.deepcopy(self.event if path.startswith("events/") else self.comp)
        if method == "PATCH":
            self.comp.update(copy.deepcopy(body))
            if self.strip_ids:
                for s in self.comp["slots"]:
                    s.pop("userId", None)
            return copy.deepcopy(self.comp)
        if method == "POST":
            return {"ok": True}
        self.fail("Unexpected method")

    def test_transport_preserves_safe_api_failure_messages(self):
        from raid_helper_publish import PublishError, transport

        for raw, expected in (
            (
                b'{"error":"Premium required TEST_SECRET"}',
                "Raid-Helper reported failure",
            ),
            (b'{"success":false}', "Raid-Helper reported failure"),
            (b"x" * 4_000_001, "Raid-Helper response too large"),
            (
                b"invalid JSON TEST_SECRET",
                "request failed or returned an unreadable response",
            ),
        ):
            with self.subTest(expected=expected):
                opener = mock.MagicMock()
                opener.open.return_value.__enter__.return_value.read.return_value = raw
                with mock.patch("raid_helper_publish.build_opener", return_value=opener):
                    with self.assertRaisesRegex(PublishError, expected) as exc:
                        transport("POST", f"comps/{self.eid}/announcements", {}, "TEST_SECRET")
                self.assertNotIn("TEST_SECRET", str(exc.exception))
                opener.open.assert_called_once()

    def test_transport_http_and_timeout_errors_remain_sanitized(self):
        from urllib.error import HTTPError

        from raid_helper_publish import PublishError, transport

        for error, expected in (
            (
                HTTPError("https://raid-helper.xyz", 403, "TEST_SECRET", {}, None),
                "HTTP 403",
            ),
            (
                TimeoutError("TEST_SECRET"),
                "request failed or returned an unreadable response",
            ),
        ):
            with self.subTest(error=type(error).__name__):
                opener = mock.MagicMock()
                opener.open.side_effect = error
                with mock.patch("raid_helper_publish.build_opener", return_value=opener):
                    with self.assertRaisesRegex(PublishError, expected) as exc:
                        transport("POST", f"comps/{self.eid}/announcements", {}, "TEST_SECRET")
                self.assertNotIn("TEST_SECRET", str(exc.exception))
                opener.open.assert_called_once()

    def test_native_template_and_separate_verified_publication(self):
        from raid_helper_publish import confirmation_text

        checked = self.publisher.inspect(self.draft)
        self.assertFalse(checked["matched"])
        self.assertEqual(
            [s["specName"] for s in checked["payload"]["slots"]],
            ["Protection1", "Restoration1", "Fire"],
        )
        synced = self.publisher.synchronize(self.draft, checked, "TEST_API_KEY")
        self.assertTrue(synced["matched"])
        self.assertFalse(any(c[0] == "POST" for c in self.calls))
        self.comp["slots"][0]["isConfirmed"] = "confirmed"
        self.comp["slots"][1]["isConfirmed"] = "cancelled"
        checked = self.publisher.inspect(self.draft)
        self.assertIn("1 confirmed", confirmation_text(checked))
        self.assertIn("1 cancelled", confirmation_text(checked))
        self.publisher.publish(self.draft, self.channel, "TEST_API_KEY")
        self.assertEqual(
            self.calls[-1],
            (
                "POST",
                f"comps/{self.eid}/announcements",
                {
                    "channelId": self.channel,
                    "description": "Please confirm or cancel your attendance using the buttons below.",
                    "mentions": "signed",
                    "confirmation": "updatingAndConfirming",
                },
                "TEST_API_KEY",
            ),
        )
        self.assertTrue(all(c[3] is None for c in self.calls if c[0] == "GET"))

    def test_identity_write_failure_blocks_post(self):
        from raid_helper_publish import PublishError

        self.strip_ids = True
        with self.assertRaisesRegex(PublishError, "NO announcement"):
            self.publisher.synchronize(self.draft, self.publisher.inspect(self.draft), "key")
        with self.assertRaisesRegex(PublishError, "No announcement"):
            self.publisher.publish(self.draft, self.channel, "key")
        self.assertFalse(any(c[0] == "POST" for c in self.calls))

    def test_missing_id_and_stale_signups_block_writes(self):
        from raid_helper_publish import PublishError

        self.event["signUps"][0]["className"] = "Absence"
        with self.assertRaisesRegex(PublishError, "no longer"):
            self.publisher.inspect(self.draft)
        self.event["signUps"][0]["className"] = "Signed"
        self.draft["groups"][0]["slots"][0]["discord_user_id"] = None
        with self.assertRaises(PublishError):
            self.publisher.inspect(self.draft)
        self.assertTrue(all(c[0] == "GET" for c in self.calls))

    def test_concurrent_edit_and_wrong_destination_block(self):
        from raid_helper_publish import PublishError

        checked = self.publisher.inspect(self.draft)
        self.comp["title"] = "Changed by another officer"
        with self.assertRaisesRegex(PublishError, "changed since"):
            self.publisher.synchronize(self.draft, checked, "key")
        with self.assertRaises(PublishError):
            self.publisher.publish(self.draft, "invalid", "key")
        self.assertTrue(all(c[0] == "GET" for c in self.calls))

    def test_publish_rechecks_live_identity_and_never_uses_names(self):
        from raid_helper_publish import PublishError

        self.publisher.synchronize(self.draft, self.publisher.inspect(self.draft), "key")
        self.comp["slots"][0]["userId"] = "123456789012345999"
        with self.assertRaisesRegex(PublishError, "does not exactly match"):
            self.publisher.publish(self.draft, self.channel, "key")
        self.assertFalse(any(c[0] == "POST" for c in self.calls))


class AttendanceHistory(unittest.TestCase):
    ids = [str(123456789012345670 + i) for i in range(4)]

    def schedule(self, tuesday="2026-12-22", sunday="2026-12-27"):
        a, b, c, d = self.ids
        players = [
            dict(
                player_id=uid,
                name=uid,
                signups=[
                    dict(night_key="n1", raid_type="10", status="available"),
                    dict(night_key="n2", raid_type="20", status="bench"),
                ],
            )
            for uid in [a, b, c, d, "gui-extra-test", "unknown-name"]
        ]
        rows = [dict(player=uid, profile_id_stable="yes") for uid in self.ids]
        rows += [
            dict(player="gui-extra-test", hypothetical="yes", profile_id_stable="yes"),
            dict(player="unknown-name", profile_id_stable="no"),
        ]
        roster = dict(
            night_key="n1",
            raid_type="10",
            run=1,
            name="Barrow Deeps",
            size=10,
            cancelled=False,
            members=[
                dict(player_id=a),
                dict(player_id=b),
                dict(player_id="gui-extra-test"),
                dict(player_id="unknown-name"),
            ],
        )
        return dict(
            profile_source="raid-helper",
            players=players,
            planning_rows=rows,
            event_sources={
                "n1_10": dict(event_id="1", date=tuesday),
                "n2_20": dict(event_id="2", date=sunday),
            },
            rosters=[
                roster,
                dict(roster, run=2, members=[dict(player_id=c)]),
                dict(
                    roster,
                    night_key="n2",
                    raid_type="20",
                    name="Hyjal",
                    size=20,
                    members=[dict(player_id=a), dict(player_id=c)],
                ),
            ],
        )

    def test_attendance_view_hides_cancelled_raids_and_distinguishes_bench(self):
        from raid_attendance import export_snapshot
        from raid_attendance_view import visible_weeks, week_raids

        a, b, c, d = self.ids
        result = self.schedule()
        result["rosters"][0]["members"][0].update(
            name="Character A", cls="Mage", role="dps", spec="Fire"
        )
        result["rosters"][0]["groups"] = [{"number": 1, "members": result["rosters"][0]["members"]}]
        result["rosters"].append(dict(result["rosters"][0], run=3, cancelled=True, members=[]))
        result["rosters"].append(
            dict(result["rosters"][0], run=4, incomplete=True, cancelled=True, members=[])
        )
        week, snapshot = export_snapshot(result)
        history = {"weeks": {week: snapshot}}
        self.assertEqual(visible_weeks(history), [week])
        raids = week_raids(history, week)
        self.assertEqual(len(raids), 3)
        first, second, hyjal = raids
        self.assertEqual(first["members"][0]["party"], 1)
        self.assertIn("Character A", [m["name"] for m in first["members"]])
        self.assertEqual(first["untracked_count"], 2)
        self.assertEqual(first["rostered_count"], 4)
        self.assertEqual([p["name"] for p in first["bench"]], [d])
        self.assertEqual([p["name"] for p in second["bench"]], [d])
        self.assertEqual([p["name"] for p in first["elsewhere"]], [c])
        self.assertEqual([p["name"] for p in second["elsewhere"]], [a, b])
        self.assertEqual([p["name"] for p in hyjal["bench"]], [b, d])
        # Older snapshots have no saved party metadata, but remain readable.
        for r in snapshot["raids"]:
            r.pop("roster_details")
        self.assertTrue(all(m["party"] is None for m in week_raids(history, week)[0]["members"]))
        for r in snapshot["raids"]:
            r["cancelled"] = True
        self.assertEqual(visible_weeks(history), [])
        self.assertEqual(week_raids(history, week), [])

    def test_attendance_view_lockout_on_other_night_is_not_bench(self):
        from raid_attendance import export_snapshot
        from raid_attendance_view import week_raids

        _a, _b, c, d = self.ids
        result = self.schedule()
        result["event_sources"]["n2_10"] = result["event_sources"]["n2_20"]
        result["players"][3]["signups"].append(
            {"night_key": "n2", "raid_type": "10", "status": "available"}
        )
        result["rosters"].append(
            dict(result["rosters"][0], night_key="n2", members=[dict(player_id=d)])
        )
        week, snapshot = export_snapshot(result)
        raids = week_raids({"weeks": {week: snapshot}}, week)
        first = raids[0]
        self.assertEqual(first["bench"], [])
        self.assertEqual({p["name"] for p in first["elsewhere"]}, {c, d})
        self.assertTrue(any("2026-12-27" in p["assignment"] for p in first["elsewhere"]))

    def test_attendance_unrostered_players_and_alphabetical_roster(self):
        import tkinter as tk

        from raid_attendance import export_snapshot, record_export
        from raid_attendance_ui import AttendanceDialog
        from raid_attendance_view import week_raids, week_unrostered

        d = self.ids[3]
        week, snapshot = export_snapshot(self.schedule())
        history = {"weeks": {week: snapshot}}
        unrostered = week_unrostered(history, week)
        names = [p["name"] for p in unrostered]
        self.assertIn(d, names)
        self.assertEqual(names, sorted(names, key=str.casefold))
        rostered = {m["name"] for r in week_raids(history, week) for m in r["members"]}
        self.assertFalse(rostered & set(names))
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No graphical display: {exc}")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "attendance_history.json"
                record_export(self.schedule(), path)
                with mock.patch("raid_attendance.ATTENDANCE_PATH", path):
                    dialog = AttendanceDialog(mock.Mock(root=root))
                    root.update()
                    pseudo = [i for i, r in dialog.items.items() if r.get("kind") == "unrostered"]
                    self.assertEqual(len(pseudo), 1)
                    self.assertEqual(dialog.raids.parent(pseudo[0]), "")
                    first = pseudo[0]
                    dialog.raids.selection_set(first)
                    dialog.show_raid()
                    self.assertEqual(dialog.detail.get(), "Unrostered players")
                    shown = [
                        dialog.members.item(i, "values")[0] for i in dialog.members.get_children()
                    ]
                    self.assertEqual(shown, [p["name"] for p in dialog.items[first]["players"]])
                    self.assertIn(d, shown)
                    raid = next(i for i, r in dialog.items.items() if "kind" not in r)
                    dialog.raids.selection_set(raid)
                    dialog.show_raid()
                    rows = [
                        dialog.members.item(i, "values")[0] for i in dialog.members.get_children()
                    ]
                    self.assertFalse(any(v.startswith("Party") or v == "Event bench" for v in rows))
                    people = [v for v in rows if "untracked" not in v]
                    self.assertEqual(people, sorted(people, key=str.casefold))
                    dialog.window.destroy()
        finally:
            root.destroy()

    def test_single_raid_players_with_the_same_name_are_kept_apart(self):
        from raid_attendance_view import week_single_raid

        def raid(night, kind, ids):
            return dict(
                night_key=night,
                raid_type=kind,
                run=1,
                name=f"{kind}-man",
                size=10,
                cancelled=False,
                rostered_count=len(ids),
                attendee_ids=ids,
            )

        snap = dict(
            events={},
            players={i: dict(name="Bob", signups=[]) for i in ("1", "2")},
            raids=[raid("n1", "10", ["1"]), raid("n2", "20", ["2"])],
        )
        singles = week_single_raid({"weeks": {"2026-12-22": snap}}, "2026-12-22")
        self.assertEqual(
            [(p["name"], p["raid"]) for p in singles],
            [("Bob", "10-man — Raid 1"), ("Bob", "20-man")],
        )

    def test_attendance_players_in_only_one_raid(self):
        from raid_attendance import export_snapshot
        from raid_attendance_view import week_raids, week_single_raid

        week, snapshot = export_snapshot(self.schedule())
        history = {"weeks": {week: snapshot}}
        singles = week_single_raid(history, week)
        names = [p["name"] for p in singles]
        self.assertEqual(names, sorted(names, key=str.casefold))
        counts = {}
        for raid in week_raids(history, week):
            for member in raid["members"]:
                counts[member["name"]] = counts.get(member["name"], 0) + 1
        self.assertEqual(set(names), {n for n, c in counts.items() if c == 1})
        self.assertTrue(all(p["raid"] for p in singles))

    def test_attendance_tentative_signups_do_not_count_as_unrostered(self):
        from raid_attendance import export_snapshot
        from raid_attendance_view import week_unrostered

        d = self.ids[3]
        week, snapshot = export_snapshot(self.schedule())
        history = {"weeks": {week: snapshot}}
        self.assertIn(d, [p["name"] for p in week_unrostered(history, week)])
        person = next(p for p in snapshot["players"].values() if p["name"] == d)
        for signup in person["signups"]:
            signup["status"] = "tentative"
        self.assertNotIn(d, [p["name"] for p in week_unrostered(history, week)])
        person["signups"].append(dict(person["signups"][0], status="available"))
        listed = {p["name"]: p for p in week_unrostered(history, week)}
        self.assertEqual(listed[d]["status"], "available")

    def test_attendance_dialog_navigates_and_refreshes_exported_weeks(self):
        import tkinter as tk

        from raid_attendance import record_export
        from raid_attendance_ui import AttendanceDialog

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No graphical display: {exc}")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "attendance_history.json"
                earliest = self.schedule()
                latest = self.schedule("2026-12-29", "2027-01-03")
                record_export(earliest, path)
                record_export(latest, path)
                with mock.patch("raid_attendance.ATTENDANCE_PATH", path):
                    original = path.read_bytes()
                    dialog = AttendanceDialog(mock.Mock(root=root))
                    root.update()
                    self.assertEqual(dialog.weeks, ["2026-12-29", "2026-12-22"])
                    self.assertEqual(len(dialog.raids.get_children()), 4)
                    self.assertEqual(len(dialog.items), 5)
                    self.assertIn("Barrow Deeps", dialog.detail.get())
                    self.assertEqual(path.read_bytes(), original)
                    dialog.previous.invoke()
                    self.assertEqual(dialog.week_box.current(), 1)
                    dialog.next.invoke()
                    self.assertEqual(dialog.week_box.current(), 0)
                    for r in latest["rosters"]:
                        r.update(cancelled=True, members=[])
                    record_export(latest, path)
                    updated = path.read_bytes()
                    dialog.refresh()
                    self.assertEqual(dialog.weeks, ["2026-12-22"])
                    self.assertEqual(len(dialog.items), 5)
                    self.assertEqual(path.read_bytes(), updated)
                    dialog.window.destroy()
        finally:
            root.destroy()

    def test_week_reexport_replaces_rosters_and_preserves_other_weeks(self):
        from raid_attendance import record_export

        a, b, c, d = self.ids
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "attendance_history.json"
            result = self.schedule()
            self.assertEqual(record_export(result, path), ("2026-12-22", "recorded"))
            initial = path.read_bytes()
            self.assertEqual(record_export(result, path), ("2026-12-22", "unchanged"))
            self.assertEqual(path.read_bytes(), initial)
            week = json.loads(initial)["weeks"]["2026-12-22"]
            self.assertEqual(set(week["players"]), set(self.ids))
            self.assertEqual(week["players"][d]["signups"][0]["status"], "available")
            self.assertEqual(week["raids"][0]["attendee_ids"], [a, b])
            self.assertEqual(week["raids"][0]["untracked_count"], 2)
            self.assertEqual(week["raids"][1]["attendee_ids"], [c])
            self.assertEqual(week["raids"][2]["attendee_ids"], [a, c])
            self.assertEqual(
                record_export(self.schedule("2026-12-29", "2027-01-03"), path),
                ("2026-12-29", "recorded"),
            )
            later = json.loads(path.read_bytes())["weeks"]["2026-12-29"]
            # Replace one player and remove a previously exported extra raid.
            # The newest edited schedule, not the number of export clicks, counts.
            result["rosters"][0]["members"] = [dict(player_id=a), dict(player_id=d)]
            result["rosters"].pop(1)
            result["rosters"][1].update(
                cancelled=True,
                incomplete=True,
                members=[],
                draft_members=[dict(player_id=c)],
            )
            self.assertEqual(record_export(result, path), ("2026-12-22", "updated"))
            saved = json.loads(path.read_bytes())["weeks"]
            self.assertEqual(saved["2026-12-29"], later)
            revised = saved["2026-12-22"]
            self.assertEqual(len(revised["raids"]), 2)
            self.assertEqual(revised["raids"][0]["attendee_ids"], [a, d])
            self.assertEqual(revised["raids"][1]["attendee_ids"], [])
            self.assertTrue(revised["raids"][1]["cancelled"])
            self.assertIn(b, revised["players"])  # unchanged signup history for bench rotation
            self.assertFalse(any(b in r["attendee_ids"] for r in revised["raids"]))

    def test_invalid_or_demo_exports_do_not_overwrite_history(self):
        from raid_attendance import record_export

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "attendance_history.json"
            result = self.schedule()
            self.assertIsNone(record_export(dict(result, profile_source="demo"), path))
            self.assertFalse(path.exists())
            with self.assertRaisesRegex(ValueError, "multiple lockout weeks"):
                record_export(self.schedule(sunday="2027-01-03"), path)
            self.assertFalse(path.exists())
            with self.assertRaisesRegex(ValueError, "no dated"):
                record_export(dict(result, event_sources={}), path)
            record_export(result, path)
            original = path.read_bytes()
            result["rosters"][1]["members"] = result["rosters"][0]["members"]
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                record_export(result, path)
            self.assertEqual(path.read_bytes(), original)
            path.write_text("broken")
            with self.assertRaisesRegex(ValueError, "invalid"):
                record_export(self.schedule(), path)
            self.assertEqual(path.read_text(), "broken")

    def test_rotation_streaks_reset_independently_and_exclude_current_week(self):
        from raid_attendance import export_snapshot, rotation_credits

        _a, b, _c, d = self.ids
        week, snap = export_snapshot(self.schedule())
        history = {"weeks": {week: snap}}
        self.assertEqual(rotation_credits(history, week, ("10", "20")), {})
        expected = {b: {"20": 1, "both": 1}, d: {"10": 1, "20": 1, "both": 1}}
        self.assertEqual(rotation_credits(history, "2026-12-29", ("10", "20")), expected)
        for week in ("2026-12-29", "2027-01-05", "2027-01-12"):
            history["weeks"][week] = snap
        credits = rotation_credits(history, "2027-01-19", ("10", "20"))
        self.assertEqual(credits[d], {"10": 3, "20": 3, "both": 3})
        self.assertEqual(credits[b], {"20": 3, "both": 3})
        revised = self.schedule("2027-01-19", "2027-01-24")
        revised["rosters"][0]["members"] = [dict(player_id=d)]
        revised["rosters"][2]["cancelled"] = True
        week, latest = export_snapshot(revised)
        history["weeks"][week] = latest
        credits = rotation_credits(history, "2027-01-26", ("10", "20"))
        self.assertEqual(credits[d], {"20": 3, "both": 3})
        # Full participation clears both individual and combined streaks.
        revised = self.schedule("2027-01-26", "2027-01-31")
        revised["rosters"][0]["members"] = [dict(player_id=d)]
        revised["rosters"][2]["members"] = [dict(player_id=d)]
        week, latest = export_snapshot(revised)
        history["weeks"][week] = latest
        self.assertNotIn(d, rotation_credits(history, "2027-02-02", ("10", "20")))

    def test_rotation_ineligible_and_same_night(self):
        from raid_attendance import export_snapshot, rotation_awards, rotation_credits

        _a, _b, _c, d = self.ids
        result = self.schedule()
        result["players"][3]["signups"][0]["status"] = "late"
        week, snap = export_snapshot(result)
        self.assertEqual(
            rotation_credits({"weeks": {week: snap}}, "2026-12-29", ("10", "20"))[d],
            {"20": 1},
        )
        snap["players"][d]["signups"][0]["status"] = "available"
        snap["players"][d]["signups"][1]["night_key"] = "n1"
        snap["raids"][2]["night_key"] = "n1"
        self.assertEqual(
            rotation_credits({"weeks": {week: snap}}, "2026-12-29", ("10", "20"))[d],
            {"10": 1, "20": 1},
        )
        weights = {
            "bench_rotation_10": 15,
            "bench_rotation_20": 20,
            "bench_rotation_both": 25,
        }
        credits = {"10": 2, "20": 1, "both": 1}
        self.assertEqual(
            list(rotation_awards(credits, weights, {"10"}, ("10", "20")).values()),
            [30, 0, 0, 0],
        )
        self.assertEqual(
            list(rotation_awards(credits, weights, {"10", "20"}, ("10", "20")).values()),
            [30, 20, 25, 0],
        )
        self.assertEqual(
            sum(
                rotation_awards(
                    credits, dict.fromkeys(weights, 0), {"10", "20"}, ("10", "20")
                ).values()
            ),
            0,
        )

    def test_rotation_uses_verified_id_and_latest_historical_export(self):
        from raid_attendance import load_rotation_credits, record_export

        _a, _b, _c, d = self.ids
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "attendance_history.json"
            result = self.schedule()
            record_export(result, path)
            target = self.schedule("2026-12-29", "2027-01-03")
            with mock.patch("raid_attendance.ATTENDANCE_PATH", path):

                def load():
                    return load_rotation_credits(
                        target["planning_rows"],
                        "raid-helper",
                        target["event_sources"],
                        dict(config(), bench_rotation_enabled=True),
                    )

                credits, warning = load()
                self.assertIsNone(warning)
                self.assertEqual(credits[d], {"10": 1, "20": 1, "both": 1})
                result["rosters"][0]["members"] = [dict(player_id=d)]
                record_export(result, path)
                self.assertEqual(load()[0][d], {"20": 1, "both": 1})
                record_export(target, path)
                self.assertEqual(load()[0][d], {"20": 1, "both": 1})
                path.write_text("corrupt")
                credits, warning = load()
                self.assertEqual(credits, {})
                self.assertIn("disabled", warning)

    def test_rotation_solver_and_manual_score_agree(self):
        c = config()
        c["bench_rotation_enabled"] = True
        c["solver"].update(time_limit_seconds=6, num_workers=1, absolute_gap_points=0)
        roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ]
        roles += [("dps", "mage", "fire")] * 7
        rows = [row(i, r, cl, sp, n1_10="yes") for i, (r, cl, sp) in enumerate(roles)]
        credits = {"10": {"10": 2, "20": 1, "both": 1}}
        players = rb.players_from_rows(rows, c["nights"], c["raids"], rotation_credits=credits)
        result = rb.solve(players, c, [], [])
        self.assertIn("10", {p.name for p, _ in result["slots"]["n1", "10"]})
        output = serialize_result(rb, players, result, c, [], [], [], "", {})
        editor = RosterEditor(
            dict(
                output,
                planning_rows=rows,
                planning_rotation_credits=credits,
                planning_buffs={"buffs": [], "group_buffs": []},
            ),
            dict(config=c),
        )
        self.assertEqual(editor.current["points"]["bench_rotation_10"], 80)
        self.assertEqual(editor.current["points"]["bench_rotation_20"], 0)
        self.assertEqual(editor.current["points"]["bench_rotation_both"], 0)
        self.assertEqual(editor.current["score"], result["solver_stats"]["score"])

    def test_rotation_toggle_disables_history_and_all_scoring_paths(self):
        from raid_attendance import load_rotation_credits
        from raid_reporting import readable_report

        c = config()
        c["bench_rotation_enabled"] = True
        c["solver"].update(time_limit_seconds=6, num_workers=1, absolute_gap_points=0)
        c["raids"]["20"] = dict(c["raids"]["10"], name="Test second raid type")
        roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ]
        roles += [("dps", "mage", "fire")] * 6
        rows = [row(i, r, cl, sp, n1_10="yes", n2_20="yes") for i, (r, cl, sp) in enumerate(roles)]
        credits = {"4": {"10": 2, "20": 1, "both": 3}}
        players = rb.players_from_rows(rows, c["nights"], c["raids"], rotation_credits=credits)
        enabled = rb.solve(players, c, [], [])
        original_weights = dict(c["weights"])
        c["bench_rotation_enabled"] = False
        with mock.patch("raid_attendance.read_history", side_effect=AssertionError("History read")):
            self.assertEqual(
                load_rotation_credits([], "raid-helper", self.schedule()["event_sources"], c),
                ({}, None),
            )
        result = rb.solve(players, c, [], [])
        expected = sum(original_weights["bench_rotation_" + t] * v for t, v in credits["4"].items())
        expected += original_weights["both_raids"]  # it goes by the same history
        self.assertEqual(
            enabled["solver_stats"]["score"] - result["solver_stats"]["score"], expected
        )
        self.assertEqual(c["weights"], original_weights)
        output = serialize_result(rb, players, result, c, [], [], [], "", {})
        self.assertFalse(output["scoring_context"]["bench_rotation_enabled"])
        self.assertTrue(all(sum(p["rotation_points"].values()) == 0 for p in output["players"]))
        self.assertIn("Disabled for this run.", readable_report(output))
        editor = RosterEditor(
            dict(
                output,
                planning_rows=rows,
                planning_rotation_credits=credits,
                planning_buffs={"buffs": [], "group_buffs": []},
            ),
            dict(config=c),
        )
        for key in ("bench_rotation_10", "bench_rotation_20", "bench_rotation_both"):
            self.assertEqual(editor.current["points"][key], 0)
        self.assertEqual(editor.current["score"], result["solver_stats"]["score"])
        self.assertEqual(
            editor.current["points"]["everyone_placed"], 10 * original_weights["everyone_placed"]
        )
        self.assertEqual(editor.current["points"]["both_raids"], 0)
        c["bench_rotation_enabled"] = True
        self.assertEqual(
            rb.solve(players, c, [], [])["solver_stats"]["score"], enabled["solver_stats"]["score"]
        )

    def test_combined_rotation_bonus_awarded_only_for_both_raids(self):
        c = config()
        c["bench_rotation_enabled"] = True
        c["solver"].update(time_limit_seconds=6, num_workers=1, absolute_gap_points=0)
        roles = [("tank", "warrior", "protection"), ("tank", "druid", "feral")]
        roles += [("healer", "priest", "holy")] * 4
        roles += [("dps", "mage", "fire")] * 14
        rows = [row(i, r, cl, sp, n1_10="yes", n2_20="yes") for i, (r, cl, sp) in enumerate(roles)]
        credits = {"19": {"both": 3}}
        players = rb.players_from_rows(rows, c["nights"], c["raids"], rotation_credits=credits)
        result = rb.solve(players, c, [], [])
        output = serialize_result(rb, players, result, c, [], [], [], "", {})
        player = next(p for p in output["players"] if p["player_id"] == "19")
        self.assertTrue(player["both"])
        self.assertEqual(player["rotation_points"]["bench_rotation_both"], 120)
        editor = RosterEditor(
            dict(
                output,
                planning_rows=rows,
                planning_rotation_credits=credits,
                planning_buffs={"buffs": [], "group_buffs": []},
            ),
            dict(config=c),
        )
        self.assertEqual(editor.current["points"]["bench_rotation_both"], 120)
        # Everyone here gets both raids; only the one who missed out before earns the bonus.
        self.assertEqual(editor.current["points"]["both_raids"], c["weights"]["both_raids"])
        self.assertEqual(editor.current["score"], result["solver_stats"]["score"])

    def test_discord_export_button_records_current_snapshot_and_handles_cancellations(
        self,
    ):
        from raid_gui import RaidApp

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "attendance_history.json"
            app = mock.Mock()
            app.running = False
            app.result = self.schedule()
            app.raid_tree.selection.return_value = ("0",)
            with (
                mock.patch("raid_attendance.ATTENDANCE_PATH", path),
                mock.patch("raid_discord_ui.DiscordExportDialog") as dialog,
                mock.patch("raid_gui.messagebox.showinfo") as info,
            ):
                RaidApp.open_discord_export(app)
                dialog.assert_called_once_with(app, 0)
                self.assertTrue(path.exists())
                for r in app.result["rosters"]:
                    r.update(cancelled=True, members=[])
                RaidApp.open_discord_export(app)
                dialog.assert_called_once()
                info.assert_called_once()
                snapshot = json.loads(path.read_bytes())["weeks"]["2026-12-22"]
                self.assertFalse(any(r["attendee_ids"] for r in snapshot["raids"]))
                app.running = True
                app.result = self.schedule()
                RaidApp.open_discord_export(app)
                self.assertEqual(json.loads(path.read_bytes())["weeks"]["2026-12-22"], snapshot)


class DiscordAndDiagnosis(unittest.TestCase):
    def test_discord_export_and_png(self):
        from PIL import Image
        from raid_discord import (
            discord_ids,
            messages,
            render_roster_image,
            roster_image,
            units,
        )

        ids = [str(123456789012345670 + i) for i in range(20)]
        members = [
            dict(
                player_id=uid,
                name=("Alt @everyone <@123> " if i == 0 else "Long player name " * 4) + str(i),
                cls="Mage",
                spec="Fire",
                role="dps",
                offspec=False,
            )
            for i, uid in enumerate(ids)
        ]
        groups = [dict(number=i + 1, members=members[i * 5 : i * 5 + 5]) for i in range(4)]
        raid = dict(
            cancelled=False,
            night="Tuesday",
            name="Hyjal Summit (20)",
            size=20,
            members=members,
            groups=groups,
            roles={"dps": 20},
        )
        rows = [dict(player=uid, profile_id_stable="yes") for uid in ids]
        rows[1]["profile_id_stable"] = "no"
        rows[2]["hypothetical"] = "yes"
        result = dict(profile_source="raid-helper", planning_rows=rows)
        parts = messages(result, raid)
        self.assertTrue(all(units(p) <= 2000 for p in parts))
        joined = "\n".join(parts)
        self.assertIn("<@" + ids[0] + ">", joined)
        self.assertNotIn("<@" + ids[1] + ">", joined)
        self.assertNotIn("<@" + ids[2] + ">", joined)
        self.assertNotIn("@everyone", joined)
        self.assertNotIn("<@123>", joined)
        self.assertEqual(joined.count("<@"), 18)
        self.assertEqual(
            parts,
            [" ".join(f"<@{uid}>" for i, uid in enumerate(ids) if i not in (1, 2))],
        )
        self.assertEqual(messages(dict(profile_source="raid-helper", planning_rows=[]), raid), [""])
        self.assertEqual(discord_ids(dict(profile_source="other", planning_rows=rows)), {})
        self.assertEqual(
            discord_ids(
                dict(
                    profile_source="raid-helper",
                    planning_rows=[dict(player="abc", discord_id=ids[0])],
                )
            ),
            {},
        )
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "image.png"
            roster_image(raid, path, "Dec 22–28")
            with Image.open(path) as im:
                self.assertEqual(im.format, "PNG")
                self.assertGreater(im.height, 600)
                full = render_roster_image(raid, "Dec 22–28")
                self.assertEqual(im.size, full.size)
                self.assertEqual(im.tobytes(), full.tobytes())
        import io
        import struct

        from raid_image_clipboard import dib_bytes, png_bytes

        dib = dib_bytes(full)
        self.assertEqual(struct.unpack_from("<ii", dib, 4), full.size)
        with Image.open(io.BytesIO(png_bytes(full))) as copied:
            self.assertEqual(copied.tobytes(), full.tobytes())

    def test_discord_ping_chunks_are_only_unique_rostered_mentions(self):
        from raid_discord import messages, units

        ids = [str(123456789012345670 + i) for i in range(120)]
        result = dict(
            profile_source="raid-helper",
            planning_rows=[dict(player=uid, profile_id_stable="yes") for uid in ids],
        )
        raid = dict(
            cancelled=False,
            members=[dict(player_id=uid) for uid in ids[:-1]] + [dict(player_id=ids[0])],
        )
        parts = messages(result, raid)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(units(part) <= 2000 for part in parts))
        self.assertEqual(" ".join(parts).split(), [f"<@{uid}>" for uid in ids[:-1]])

    def test_copy_image_uses_full_resolution_and_reports_errors(self):
        from PIL import Image
        from raid_discord_ui import DiscordExportDialog

        dialog = mock.Mock()
        dialog.full_image = Image.new("RGB", (1220, 876))
        dialog.window.winfo_id.return_value = 44
        with mock.patch("raid_discord_ui.copy_image") as copied:
            DiscordExportDialog.copy_raid_image(dialog)
        copied.assert_called_once_with(dialog.full_image, 44)
        dialog.status.set.assert_called_once()
        dialog.status.reset_mock()
        with (
            mock.patch("raid_discord_ui.copy_image", side_effect=OSError("busy")),
            mock.patch("raid_discord_ui.messagebox.showerror") as error,
        ):
            DiscordExportDialog.copy_raid_image(dialog)
        error.assert_called_once()
        dialog.status.set.assert_not_called()

    def test_visual_board_hit_testing_and_validated_swap(self):
        from raid_visual_editor_ui import VisualRosterEditorDialog, hit_target

        c = config()
        roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] + [("dps", "mage", "fire")] * 6
        rows = [row(i, r, cl, s, n1_10="yes") for i, (r, cl, s) in enumerate(roles)]
        members = [dict(player_id=str(i), role=r) for i, (r, _, _) in enumerate(roles)]
        roster = dict(
            night_key="n1",
            raid_type="10",
            run=1,
            size=10,
            cancelled=False,
            groups=[
                dict(number=1, members=members[:5]),
                dict(number=2, members=members[5:]),
            ],
        )
        editor = RosterEditor(
            dict(rosters=[roster], planning_rows=rows), dict(config=c, cross_role=True)
        )
        a = ("n1", "10", 0)
        b = ("n1", "10", 1)
        src = (a, "4")
        dest = (b, "5")
        boxes = [((0, 0, 100, 100), (b, None)), ((10, 10, 70, 40), dest)]
        self.assertEqual(hit_target(boxes, 20, 20), dest)
        self.assertEqual(hit_target(boxes, 80, 80), (b, None))
        self.assertIsNone(hit_target(boxes, 110, 110))
        dialog = mock.Mock()
        dialog.editor = editor
        VisualRosterEditorDialog.do_move(dialog, src, dest)
        self.assertIn(("4", "dps"), editor.layout[b])
        self.assertIn(("5", "dps"), editor.layout[a])
        self.assertEqual(dialog.node, (b, "4"))
        before = editor.layout.copy()
        VisualRosterEditorDialog.do_move(dialog, (b, "4"), (a, None))
        self.assertEqual(editor.layout, before)
        self.assertIn("Party is full", dialog.status.set.call_args.args[0])


class AdditionalRaidRecruitment(unittest.TestCase):
    SMALL = [
        ("tank", "warrior", "protection"),
        ("tank", "druid", "feral"),
        ("healer", "priest", "holy"),
        ("healer", "shaman", "restoration"),
    ] + [("dps", "mage", "fire")] * 6
    LARGE = (
        SMALL[:4]
        + [("healer", "druid", "restoration"), ("healer", "paladin", "holy")]
        + [("dps", "rogue", "combat")] * 14
    )

    def make_players(self, c, events):
        rows = []
        rosters = []
        for night, raid_type, roles, scheduled in events:
            members = []
            for role, cls, spec in roles:
                i = len(rows)
                rows.append(row(i, role, cls, spec, **{f"{night}_{raid_type}": "yes"}))
                members.append(dict(player_id=str(i), role=role))
            if scheduled:
                rosters.append(
                    dict(
                        cancelled=False,
                        night_key=night,
                        raid_type=raid_type,
                        run=1,
                        size=c["raids"][raid_type]["size"],
                        members=members,
                    )
                )
        return rows, rosters, rb.players_from_rows(rows, c["nights"], c["raids"])

    def test_twenty_man_cheaper_and_rebuild(self):
        c = config()
        rows, rosters, players = self.make_players(
            c, [("n1", "10", self.SMALL, True), ("n2", "20", self.LARGE[:19], False)]
        )
        plan = rr.calculate(players, c, rosters, lambda *a, **k: None)
        self.assertTrue(plan["minimum_proven"])
        self.assertEqual((plan["raid_type"], plan["night"]), ("20", "n2"))
        self.assertEqual(len(plan["recruits"]), 1)
        self.assertTrue(plan["recruits"][0]["name"].startswith("PUG "))
        self.assertIn("1 PUG", plan["message"])
        self.assertIn("PUGs added to the list.", plan["message"])
        self.assertEqual(plan["recruits"][0]["availability"], ["n2_20"])
        self.assertIn("Extra 20-man", plan["message"])
        self.assertIn("20 seats", plan["message"])
        validate_recruits(plan["recruits"], rows)
        players = rb.players_from_rows(rows, c["nights"], c["raids"])
        c["solver"]["time_limit_seconds"] = 5
        result = rb.solve_once(players, c, [], [])
        active = result["active_raids"]
        self.assertEqual(len(active), 2)
        self.assertEqual(
            {(n, result["raid_instances"][rid]["raid_type"]) for n, rid in active},
            {("n1", "10"), ("n2", "20")},
        )
        self.assertEqual(sum(len(result["slots"][slot]) for slot in active), 30)

    def test_only_the_wanted_raid_is_planned(self):
        """Hyjal needs 1 PUG and Barrow 2, but the chosen button decides."""
        c = config()
        _, rosters, players = self.make_players(
            c, [("n1", "10", self.SMALL[:8], False), ("n2", "20", self.LARGE[:19], False)]
        )
        for wanted, night, count in (("10", "n1", 2), ("20", "n2", 1), (None, "n2", 1)):
            plan = rr.calculate(players, c, rosters, lambda *a, **k: None, wanted)
            self.assertEqual((plan["night"], len(plan["recruits"])), (night, count), wanted)
            self.assertIn(wanted, (None, plan["raid_type"]))

    def test_message_when_the_wanted_raid_cannot_be_added(self):
        c = config()
        _, rosters, players = self.make_players(c, [("n1", "20", self.LARGE, True)])
        c["event_slots"] = ["n1_20"]
        for wanted, text in (
            ("20", "Every Hyjal Summit event this week already has its raid"),
            ("10", "There is no Barrow Deeps event this week"),
        ):
            plan = rr.calculate(players, c, rosters, lambda *a, **k: None, wanted)
            self.assertFalse(plan["feasible"])
            self.assertEqual(plan["recruits"], [])
            self.assertIn(text, plan["message"])

    def test_no_second_twenty_man_on_either_night(self):
        c = config()
        _, rosters, players = self.make_players(
            c,
            [
                ("n1", "20", self.LARGE, True),
                ("n2", "20", self.LARGE, True),
                ("n1", "10", self.SMALL, False),
            ],
        )
        with mock.patch.object(rr, "_plan", wraps=rr._plan) as search:
            plan = rr.calculate(players, c, rosters, lambda *a, **k: None)
        self.assertEqual(
            {(call.args[-2], call.args[-1]) for call in search.call_args_list},
            {("n1", "10"), ("n2", "10")},
        )
        self.assertEqual(plan["raid_type"], "10")
        self.assertEqual(plan["recruits"], [])
        self.assertTrue(plan["minimum_proven"])

    def test_twenty_man_missing_healer(self):
        c = config()
        roles = self.LARGE[:5] + self.LARGE[6:]  # 19 signups, only three healers
        rows, rosters, players = self.make_players(c, [("n1", "20", roles, False)])
        plan = rr.calculate(players, c, rosters, lambda *a, **k: None)
        self.assertTrue(plan["minimum_proven"])
        self.assertEqual((plan["raid_type"], plan["night"]), ("20", "n1"))
        self.assertEqual([r["role"] for r in plan["recruits"]], ["healer"])
        self.assertEqual(plan["recruits"][0]["availability"], ["n1_20"])
        validate_recruits(plan["recruits"], rows)

    def test_existing_raid_must_fill_and_recruit_availability_is_exact(self):
        c = config()
        _, rosters, players = self.make_players(
            c,
            [("n1", "20", self.LARGE[:19], True), ("n1", "10", self.SMALL[:9], False)],
        )
        plan = rr.calculate(players, c, rosters, lambda *a, **k: None)
        self.assertTrue(plan["minimum_proven"])
        self.assertEqual((plan["raid_type"], plan["night"]), ("10", "n1"))
        self.assertEqual(
            Counter(tuple(r["availability"]) for r in plan["recruits"]),
            {("n1_20",): 1, ("n1_10",): 1},
        )

    def test_tied_full_rosters_prefer_larger_and_zero_recruit_plans(self):
        c = config()
        _, rosters, players = self.make_players(
            c, [("n1", "10", self.SMALL, False), ("n2", "20", self.LARGE, False)]
        )

        # The mandatory-activation constraint can demand both when both are
        # already viable. Test the deterministic cross-candidate tie rule
        # independently, with model results that are individually feasible.
        def search(players, c, counts, previous, prior_slots, n, t):
            if (n, t) not in (("n1", "10"), ("n2", "20")):
                return None, rr.cp_model.INFEASIBLE
            size = c["raids"][t]["size"]
            return dict(
                feasible=True,
                recruits=[],
                night=n,
                raid_type=t,
                kind=f"{size}-man",
                capacity=size,
                penalty=0,
                minimum_proven=True,
            ), rr.cp_model.OPTIMAL

        with mock.patch.object(rr, "_plan", side_effect=search):
            plan = rr.calculate(players, c, rosters, lambda *a, **k: None)
        self.assertEqual(plan["raid_type"], "20")
        self.assertEqual(plan["recruits"], [])
        self.assertTrue(plan["minimum_proven"])


class Relationships(unittest.TestCase):
    def test_pair_storage_and_identity_scope(self):
        from player_profiles import restrict_relationships

        rows = [
            dict(row(i, "dps", "mage", "fire", n1_10="yes"), profile_id_stable="yes")
            for i in (1, 2)
        ]
        c = config()
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "player_profiles.json"
            store = ProfileStore(path)
            store.observe(rows, "raid-helper", c["nights"], c["raids"])
            store.set_relationship("raid-helper", "2", "1", "friend")
            self.assertEqual(
                ProfileStore(path).relationship_pairs("raid-helper"),
                [dict(a="1", b="2", kind="friend")],
            )
            store.set_relationship("raid-helper", "1", "2", "avoid")
            pairs = store.relationship_pairs("raid-helper")
            self.assertEqual(len(pairs), 1)
            self.assertEqual(pairs[0]["kind"], "avoid")
            with self.assertRaises(ValueError):
                store.set_relationship("raid-helper", "1", "1", "friend")
            rows[0]["character"] = "AnotherAlt"
            self.assertEqual(restrict_relationships(rows, "raid-helper", pairs), pairs)
            rows[0]["profile_id_stable"] = "no"
            self.assertEqual(restrict_relationships(rows, "raid-helper", pairs), [])
            store.remove_relationship("raid-helper", "2", "1")
            self.assertEqual(ProfileStore(path).relationship_pairs("raid-helper"), [])

    def test_relationships_preserve_primary_and_assignments(self):
        c = config()
        c["solver"].update(time_limit_seconds=3, absolute_gap_points=0)
        c["solver"]["early_stop"]["enabled"] = False
        c["relationships"].update(max_score_loss=0, time_limit_seconds=10)
        roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ]
        roles *= 2
        roles += [("dps", "mage", "fire")] * 12
        rows = [row(i, r, cl, s, n1_10="yes") for i, (r, cl, s) in enumerate(roles)]
        players = rb.players_from_rows(rows, c["nights"], c["raids"])
        baseline = rb.solve_once(players, c, [], [])
        rosters = [members for members in baseline["slots"].values() if members]
        self.assertEqual(sorted(map(len, rosters)), [10, 10])
        a = [p.name for p, r in rosters[0] if r == "dps"]
        b = [p.name for p, r in rosters[1] if r == "dps"]
        pairs = [
            dict(a=a[0], b=a[1], kind="avoid"),
            dict(a=a[0], b=b[0], kind="friend"),
        ]
        final = rb.optimize_relationships(players, c, [], [], baseline, pairs)
        self.assertEqual(final["relationship_summary"]["score"], 1)
        self.assertGreaterEqual(final["solver_stats"]["score"], baseline["solver_stats"]["score"])
        self.assertEqual(final["active_raids"], baseline["active_raids"])
        self.assertEqual(
            {k: len(v) for k, v in final["slots"].items()},
            {k: len(v) for k, v in baseline["slots"].items()},
        )
        self.assertEqual(
            Counter(p.name for members in final["slots"].values() for p, _ in members),
            Counter(p.name for members in baseline["slots"].values() for p, _ in members),
        )
        self.assertEqual(final["short"], baseline["short"])


class RaidViability(unittest.TestCase):
    def solve(self, roles):
        c = config()
        c["solver"]["time_limit_seconds"] = 5
        c["solver"]["early_stop"]["enabled"] = False
        rows = [row(i, r, cl, s, n1_10="yes") for i, (r, cl, s) in enumerate(roles)]
        players = rb.players_from_rows(rows, c["nights"], c["raids"])
        result = rb.solve_once(players, c, [], [])
        result["solver_passes"] = [result["solver_stats"]]
        output = serialize_result(rb, players, result, c, [], [], [], "", {})
        return c, players, result, output

    def test_cancelled_report_names_the_full_raid(self):
        import contextlib
        import io

        c = config()
        c["nights"] = {"n1": c["nights"]["n1"]}
        # The role minimums add up to the whole raid, so every seat needs a qualified player.
        rc = dict(c["raids"]["10"], min_healers=3, run=1, raid_type="10")
        result = dict(
            slots={},
            active_raids=set(),
            cancelled={("n1", "10"): 0},
            raid_instances={"10": rc},
            optimal=True,
        )
        report = io.StringIO()
        with contextlib.redirect_stdout(report):
            rb.report([], result, c, [], [])
        self.assertIn("10 role-qualified players needed", report.getvalue())
        self.assertNotIn("9 role-qualified players needed", report.getvalue())

    def test_a_raid_needs_every_seat_filled(self):
        import raid_viability as v

        c = config()
        for key in ("10", "20"):
            rc = dict(c["raids"][key], run=1, raid_type=key)
            self.assertEqual({sum(vec) for vec in v.demands(rc, 1)}, {rc["size"]})
            roles = [("tank", 1)] * rc["min_tanks"] + [("healer", 1)] * rc["min_healers"]
            roles += [("dps", 1)] * (rc["size"] - len(roles))
            self.assertTrue(v.ready(list(enumerate(r for r, _ in roles)), rc))
            self.assertFalse(v.ready(list(enumerate(r for r, _ in roles[:-1])), rc))

    def test_dps_only_is_incomplete_not_scheduled(self):
        c, players, result, output = self.solve([("dps", "mage", "fire")] * 12)
        self.assertFalse(result["active_raids"])
        self.assertEqual(output["metrics"]["raids"], 0)
        self.assertEqual(output["metrics"]["filled"], 0)
        self.assertEqual(output["metrics"]["placed"], 0)
        draft = next(r for r in output["rosters"] if r.get("incomplete"))
        self.assertEqual(len(draft["draft_members"]), 6)
        self.assertEqual(Counter(draft["draft_vacancies"]), {"tank": 2, "healer": 2})
        self.assertEqual(draft["seats_needed"], 4)
        self.assertEqual(draft["shortages"], {"tank": 2, "healer": 2, "dps": 0})
        self.assertFalse(draft["members"])
        from raid_discord import messages

        self.assertEqual(messages(output, draft), [])
        plan = rr.calculate(players, c, output["rosters"], lambda *a, **k: None)
        self.assertTrue(plan["minimum_proven"])
        self.assertEqual(Counter(r["role"] for r in plan["recruits"]), {"tank": 2, "healer": 2})

    def test_protect_support_and_require_full_raid(self):
        support = [("tank", "warrior", "protection")] * 2 + [("healer", "priest", "holy")] * 2
        for dps in (4, 5, 6, 16):
            with self.subTest(dps=dps):
                _c, _players, _result, output = self.solve(
                    support + [("dps", "mage", "fire")] * dps
                )
                self.assertEqual(output["metrics"]["raids"], int(dps >= 6))
                if dps < 6:
                    d = next(r for r in output["rosters"] if r.get("incomplete"))
                    self.assertEqual(
                        Counter(p["role"] for p in d["draft_members"]),
                        {"tank": 2, "healer": 2, "dps": dps},
                    )
                    self.assertEqual(d["seats_needed"], 6 - dps)
                    if dps == 4:
                        self.assertEqual(d["draft_vacancies"], ["dps", "flex"])
                    self.assertFalse(d["members"])
                else:
                    r = next(r for r in output["rosters"] if not r["cancelled"])
                    self.assertEqual(r["roles"]["tank"], 2)
                    self.assertEqual(r["roles"]["healer"], 2)
                    self.assertEqual(len(r["members"]), 10)
                    if dps == 16:
                        self.assertTrue(
                            any(r.get("incomplete") and r["run"] == 2 for r in output["rosters"])
                        )

    def test_draft_reserves_missing_tank_even_with_excess_dps(self):
        import contextlib
        import io

        c, players, result, output = self.solve(
            [
                ("tank", "warrior", "protection"),
                ("healer", "priest", "holy"),
                ("healer", "shaman", "restoration"),
            ]
            + [("dps", "mage", "fire")] * 10
        )
        draft = next(r for r in output["rosters"] if r.get("incomplete"))
        self.assertEqual(len(draft["draft_members"]), 9)
        self.assertEqual(
            Counter(p["role"] for p in draft["draft_members"]),
            {"tank": 1, "healer": 2, "dps": 6},
        )
        self.assertEqual(draft["draft_vacancies"], ["tank"])
        self.assertEqual(draft["seats_needed"], 1)
        self.assertEqual(output["metrics"]["raids"], 0)
        report = io.StringIO()
        with contextlib.redirect_stdout(report):
            rb.report(players, result, c, [], [])
        self.assertIn("EMPTY — TANK needed", report.getvalue())
        self.assertIn("Proposed 9/10", report.getvalue())
        try:
            from raid_gui import RaidApp
        except ImportError:
            return
        # Exercise actual GUI rendering without requiring a graphical display.
        app = mock.Mock()
        app.result = {"rosters": [draft]}
        app.raid_tree.selection.return_value = ["0"]
        app.party_tree.get_children.return_value = []
        app.effect_tree.get_children.return_value = []
        RaidApp.show_raid(app)
        inserted = [call.kwargs["values"] for call in app.party_tree.insert.call_args_list]
        self.assertEqual(len(inserted), 10)
        self.assertIn(("Draft", "EMPTY", "Tank", "Required role", ""), inserted)

    def test_twenty_man_draft_reserves_support_and_open_slots(self):
        import raid_viability as v

        c = config()
        roles = (
            [("tank", "warrior", "protection")] * 2
            + [("healer", "priest", "holy")] * 3
            + [("dps", "mage", "fire")] * 18
        )
        players = rb.players_from_rows(
            [row(i, r, cl, s, n1_20="yes") for i, (r, cl, s) in enumerate(roles)],
            c["nights"],
            c["raids"],
        )
        members = v.draft_members(players, c["raids"]["20"])
        self.assertEqual(len(members), 19)
        self.assertEqual(Counter(r for _, r in members), {"tank": 2, "healer": 3, "dps": 14})

    def test_distinct_flexible_players(self):
        import raid_viability as v

        rc = config()["raids"]["10"]
        roles = [["tank", "healer", "dps"]] * 3 + [["dps"]] * 9
        self.assertFalse(v.pool_can_fill(roles, rc, 1))
        roles.append(["tank", "healer", "dps"])
        self.assertTrue(v.pool_can_fill(roles, rc, 1))


class RaidHelperDates(unittest.TestCase):
    @staticmethod
    def ts(y, m, d, h, minute=0):
        return int(datetime(y, m, d, h, minute, tzinfo=timezone.utc).timestamp())

    def test_timestamp_first_and_timezone(self):
        ev = dict(id="1", date="23-12-2026", startTime=str(self.ts(2026, 12, 23, 2)))
        warnings = []
        self.assertEqual(rh.date_of(ev, warnings=warnings), date(2026, 12, 22))
        self.assertEqual(len(warnings), 1)
        self.assertIn("America/New_York", warnings[0])
        self.assertEqual(rh.date_of(ev, "UTC"), date(2026, 12, 23))
        ev.update(date="02-07-2026", startTime=self.ts(2026, 7, 2, 4, 30))
        self.assertEqual(rh.date_of(ev), date(2026, 7, 2))  # EDT, not fixed EST

    def test_fallback_and_invalid_input(self):
        self.assertEqual(rh.date_of(dict(date="22-12-2026")), date(2026, 12, 22))
        self.assertEqual(rh.date_of(dict(date="22-12-2026", startTime="")), date(2026, 12, 22))
        self.assertEqual(
            rh.date_of(dict(date="invalid", startTime=self.ts(2026, 12, 23, 2))),
            date(2026, 12, 22),
        )
        with self.assertRaisesRegex(rh.RaidHelperError, "invalid startTime"):
            rh.date_of(dict(id="2", date="22-12-2026", startTime="oops"))
        with self.assertRaisesRegex(rh.RaidHelperError, "no valid startTime or date"):
            rh.date_of(dict(id="2", date="oops"))
        with self.assertRaisesRegex(rh.RaidHelperError, "Unknown event timezone"):
            rh.date_of(dict(startTime=self.ts(2026, 12, 23, 2)), "Not/AZone")

    def test_late_night_mapping_and_export_metadata(self):
        c = config()
        events = [
            dict(
                id="1",
                title="10 Man",
                date="23-12-2026",
                startTime=self.ts(2026, 12, 23, 2),
                signUps=[],
            ),
            dict(
                id="2",
                title="20 Man",
                date="28-12-2026",
                startTime=self.ts(2026, 12, 28, 2),
                signUps=[],
            ),
        ]
        sources = {}
        _, summary, warnings = rh.events_to_rows(events, c, event_sources=sources)
        self.assertEqual(sources["n1_10"]["date"], "2026-12-22")
        self.assertEqual(sources["n2_20"]["date"], "2026-12-27")
        self.assertIn("22-12-2026", summary[0])
        self.assertEqual(len(warnings), 2)

    def test_tuesday_reset_boundary(self):
        before = dict(
            id="1",
            title="10 Man",
            date="29-12-2026",
            startTime=self.ts(2026, 12, 29, 4, 59),
            signUps=[],
        )
        after = dict(
            id="2",
            title="20 Man",
            date="29-12-2026",
            startTime=self.ts(2026, 12, 29, 5),
            signUps=[],
        )
        self.assertEqual(rh.lockout_week_start(rh.date_of(before)), date(2026, 12, 22))
        self.assertEqual(rh.lockout_week_start(rh.date_of(after)), date(2026, 12, 29))
        with self.assertRaisesRegex(rh.RaidHelperError, "multiple Tuesday-Monday lockout weeks"):
            rh.events_to_rows([before, after], config())


class SignupPriority(unittest.TestCase):
    def test_import_retains_status_per_event_and_tentative_exclusion(self):
        c = config()

        def signup(uid, status):
            return dict(
                userId=str(uid),
                name=f"P{uid}",
                className=status,
                specName="Fire",
                roleName="DPS",
            )

        events = [
            dict(
                id="10",
                title="10 Man",
                date="22-12-2026",
                signUps=[
                    signup(1, "Tentative"),
                    signup(2, "Bench"),
                    signup(3, "Mage"),
                    signup(4, "Late"),
                ],
            ),
            dict(id="20", title="20 Man", date="22-12-2026", signUps=[signup(1, "Mage")]),
        ]
        rows, summary, _ = rh.events_to_rows(events, c)
        players = {p.name: p for p in rb.players_from_rows(rows, c["nights"], c["raids"])}
        self.assertEqual(players["1"].signup_state("n1", "10"), "tentative")
        self.assertNotEqual(players["1"].signup_state("n1", "10"), "available")
        self.assertEqual(players["1"].signup_state("n1", "20"), "available")
        self.assertEqual(players["2"].signup_state("n1", "10"), "bench")
        self.assertNotEqual(players["2"].signup_state("n1", "10"), "available")
        self.assertEqual(players["3"].signup_state("n1", "10"), "available")
        self.assertEqual(players["4"].signup_bonus("n1", "10", c["weights"]), 500)
        self.assertEqual(players["2"].signup_bonus("n1", "10", c["weights"]), 1450)
        self.assertIn("1 bench", summary[1])
        excluded, _, _ = rh.events_to_rows(events, c, tentative="exclude")
        p = next(
            p for p in rb.players_from_rows(excluded, c["nights"], c["raids"]) if p.name == "1"
        )
        self.assertEqual(p.avail, {("n1", "20")})

    def _solve(self, rows):
        c = config()
        c["solver"].update(time_limit_seconds=5, num_workers=1, absolute_gap_points=0)
        c["solver"]["early_stop"]["enabled"] = False
        c["relationships"]["enabled"] = False
        players = rb.players_from_rows(rows, c["nights"], c["raids"])
        result = rb.solve(players, c, [], [])
        return c, players, result

    def test_confirmed_gets_spare_seats_and_fallbacks_still_fill(self):
        roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] + [("dps", "mage", "fire")] * 8
        rows = [
            row(
                i,
                r,
                cl,
                s,
                n1_10="yes",
                n1_10_status=(
                    "tentative"
                    if i == 0
                    else "bench"
                    if i == 2
                    else "tentative"
                    if i == 4
                    else "bench"
                    if i == 5
                    else "available"
                ),
            )
            for i, (r, cl, s) in enumerate(roles)
        ]
        c, players, result = self._solve(rows)
        members = result["slots"]["n1", "10"]
        ids = {p.name for p, r in members}
        self.assertEqual(len(ids), 10)
        self.assertEqual(ids, {"0", "1", "2", "3", "6", "7", "8", "9", "10", "11"})
        self.assertEqual(sum(p.signup_state("n1", "10") == "available" for p, r in members), 8)
        output = serialize_result(rb, players, result, c, [], [], [], "", {})
        roster = next(r for r in output["rosters"] if not r["cancelled"])
        self.assertEqual(
            Counter(p["signup_status"] for p in roster["members"]),
            {"available": 8, "tentative": 1, "bench": 1},
        )
        editor = RosterEditor(
            dict(
                output,
                planning_rows=rows,
                planning_buffs={"buffs": [], "group_buffs": []},
            ),
            dict(config=c),
        )
        self.assertEqual(
            editor.current["points"]["confirmed_signup"],
            8 * c["weights"]["confirmed_signup"] + c["weights"]["bench_signup"],
        )
        before = editor.current["score"]
        # An identical tentative player earns neither the signup nor the first-raid bonus.
        party = next(k for k, m in editor.layout.items() if any(pid == "6" for pid, r in m))
        editor.move("4", ("n1", None, None), party, "6")
        lost = c["weights"]["confirmed_signup"] + c["weights"]["everyone_placed"]
        self.assertEqual(editor.current["score"], before - lost)

    def test_bench_and_late_weight_order(self):
        roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] + [("dps", "mage", "fire")] * 8
        rows = [
            row(
                i,
                r,
                cl,
                s,
                n1_10="yes",
                n1_10_status={9: "bench", 10: "late", 11: "tentative"}.get(i, "available"),
            )
            for i, (r, cl, s) in enumerate(roles)
        ]
        _c, _players, result = self._solve(rows)
        self.assertEqual(
            {p.name for p, r in result["slots"]["n1", "10"]},
            {str(i) for i in range(10)},
        )
        _c, _players, result = self._solve([r for r in rows if r["player"] != "9"])
        self.assertIn("10", {p.name for p, r in result["slots"]["n1", "10"]})
        self.assertNotIn("11", {p.name for p, r in result["slots"]["n1", "10"]})

    def test_weekly_lockout_prefers_confirmed_night_not_player_global_status(self):
        base = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] + [("dps", "mage", "fire")] * 6
        # Night 1 can be filled without player 99; night 2 needs 99 for its tenth seat.
        rows = [
            row(i + offset, r, cl, s, **{n + "_10": "yes"})
            for n, offset, group in (("n1", 0, base), ("n2", 10, base[:9]))
            for i, (r, cl, s) in enumerate(group)
        ]
        rows.append(
            row(
                99,
                "dps",
                "mage",
                "fire",
                n1_10="yes",
                n1_10_status="tentative",
                n2_10="yes",
                n2_10_status="available",
            )
        )
        _c, _players, result = self._solve(rows)
        self.assertEqual(len(result["slots"]["n1", "10"]), 10)
        self.assertEqual(len(result["slots"]["n2", "10"]), 10)
        self.assertIn("99", {p.name for p, r in result["slots"]["n2", "10"]})
        self.assertNotIn("99", {p.name for p, r in result["slots"]["n1", "10"]})


class RaidRules(unittest.TestCase):
    def test_hunter_spec_normalization_and_role_signup_changes(self):
        c = config()
        for first, second in (("Marksman", "Survival"), ("Survival", "Marksmanship")):
            events = [
                dict(
                    id="1",
                    title="10 Man",
                    date="22-12-2026",
                    signUps=[
                        dict(
                            userId="hunt",
                            name="Hunter",
                            className="Hunter",
                            specName=first,
                            roleName="DPS",
                        ),
                        dict(
                            userId="druid",
                            name="Druid",
                            className="Druid",
                            specName="Restoration",
                            roleName="Healers",
                        ),
                    ],
                ),
                dict(
                    id="2",
                    title="20 Man",
                    date="27-12-2026",
                    signUps=[
                        dict(
                            userId="hunt",
                            name="Hunter",
                            className="Hunter",
                            specName=second,
                            roleName="DPS",
                        ),
                        dict(
                            userId="druid",
                            name="Druid",
                            className="Druid",
                            specName="Balance",
                            roleName="DPS",
                        ),
                    ],
                ),
            ]
            rows, _, warnings = rh.events_to_rows(events, c)
            self.assertEqual(warnings, [])
            hunter, druid = rb.players_from_rows(
                rows, c["nights"], c["raids"], allow_cross_role=True
            )
            for n, t in hunter.avail:
                self.assertEqual(hunter.for_event(n, t).spec, "marksmanship")
                self.assertEqual(hunter.for_event(n, t).dps_style("dps"), "ranged")
            self.assertEqual(druid.for_event("n1", "10").role, "healer")
            self.assertEqual(druid.for_event("n2", "20").role, "dps")
            self.assertIn("healer", druid.for_event("n2", "20").allowed_roles())
        p = rb.players_from_rows(
            [
                row(
                    1,
                    "dps",
                    "hunter",
                    "survival",
                    n1_10="yes",
                    n2_20="yes",
                    n2_20_spec="marksman",
                )
            ],
            c["nights"],
            c["raids"],
        )[0]
        self.assertEqual(p.for_event("n1", "10").spec, "marksmanship")
        single = rb.players_from_rows(
            [row(1, "dps", "hunter", "survival", n1_10="yes")], c["nights"], c["raids"]
        )[0]
        self.assertEqual(single.dps_style("dps"), "melee")

    def test_minimum_role_changes_and_necessary_cross_role_chain(self):
        from itertools import product
        from types import SimpleNamespace

        import raid_viability as v
        from ortools.sat.python import cp_model

        rc = dict(size=5, min_tanks=1, max_tanks=1, min_healers=1, max_healers=2, min_dps=2)
        cases = [
            [
                ("tank", ["tank", "dps"]),
                ("healer", ["healer", "dps"]),
                ("dps", ["dps", "tank", "healer"]),
                ("dps", ["dps"]),
                ("dps", ["dps"]),
            ],
            [
                ("tank", ["tank", "healer", "dps"]),
                ("dps", ["dps", "tank"]),
                ("dps", ["dps"]),
                ("dps", ["dps"]),
                ("dps", ["dps"]),
            ],
            [
                ("healer", ["healer", "dps"]),
                ("healer", ["healer", "dps"]),
                ("healer", ["healer", "dps"]),
                ("tank", ["tank", "dps"]),
                ("dps", ["dps"]),
            ],
        ]
        for signatures in cases:
            expected = min(
                sum(a != signed for a, (signed, _) in zip(assignment, signatures))
                for assignment in product(*(allowed for _, allowed in signatures))
                if all(
                    lo <= assignment.count(role) <= hi
                    for role, lo, hi in zip(v.ROLES, v.minimums(rc), v.maximums(rc))
                )
            )
            m = cp_model.CpModel()
            entries = []
            changes = []
            for i, (signed, allowed) in enumerate(signatures):
                p = SimpleNamespace(role=signed, allowed_roles=lambda allowed=allowed: allowed)
                xs = []
                for role in allowed:
                    x = m.NewBoolVar(f"{i}_{role}")
                    entries.append((p, role, x))
                    xs.append(x)
                    if role != signed:
                        changes.append(x)
                m.Add(sum(xs) == 1)
            counts = {role: sum(x for _, r, x in entries if r == role) for role in v.ROLES}
            for role, lo, hi in zip(v.ROLES, v.minimums(rc), v.maximums(rc)):
                m.AddLinearConstraint(counts[role], lo, hi)
            v.enforce_minimum_role_changes(m, entries, rc, counts, "test")
            m.Maximize(sum(changes))  # even an adversarial score cannot create needless changes
            solver = cp_model.CpSolver()
            self.assertEqual(solver.Solve(m), cp_model.OPTIMAL)
            self.assertEqual(solver.Value(sum(changes)), expected)

    def test_support_role_learned_by_same_class_only(self):
        c = config()
        r = row(
            1,
            "tank",
            "paladin",
            "protection",
            n1_10="yes",
            n2_20="yes",
            n2_20_role="healer",
            n2_20_spec="holy",
        )
        p = rb.players_from_rows([r], c["nights"], c["raids"], allow_cross_role=True)[0]
        self.assertEqual(p.for_event("n1", "10").spec_for_role("healer"), "holy")
        self.assertEqual(p.for_event("n2", "20").spec_for_role("tank"), "protection")
        self.assertEqual(p.avail, {("n1", "10"), ("n2", "20")})
        r["n2_20_class"] = "priest"
        p = rb.players_from_rows([r], c["nights"], c["raids"], allow_cross_role=True)[0]
        self.assertNotIn("tank", p.for_event("n2", "20").allowed_roles())

    def test_signup_scope_cross_role_and_absence(self):
        c = config()
        r = row(
            1,
            "dps",
            "druid",
            "balance",
            n1_10="yes",
            n2_20="yes",
            n2_20_role="healer",
            n2_20_spec="restoration",
        )
        p = rb.players_from_rows([r], c["nights"], c["raids"], allow_cross_role=True)[0]
        self.assertEqual(p.avail, {("n1", "10"), ("n2", "20")})
        self.assertEqual(p.for_event("n1", "10").spec_for_role("healer"), "restoration")
        strict = rb.players_from_rows([r], c["nights"], c["raids"])[0]
        self.assertEqual(strict.allowed_roles(), ["dps"])
        r["n2_10"] = "absent"
        p = rb.players_from_rows([r], c["nights"], c["raids"], allow_cross_role=True)[0]
        self.assertEqual(p.avail, {("n1", "10"), ("n2", "20")})
        self.assertEqual(p.status["n2"], "available")
        self.assertIn("healer", p.allowed_roles())
        self.assertEqual(len(p.warnings), 1)
        self.assertIn("Barrow Deeps", p.warnings[0])
        self.assertIn("Hyjal Summit", p.warnings[0])
        self.assertIn(c["nights"]["n2"], p.warnings[0])

    def test_absence_is_raid_specific_and_only_valid_signups_count(self):
        c = config()
        for marks, expected, status, warnings in [
            (dict(n1_10="ABSENT", n1_20="yes"), {("n1", "20")}, "available", 1),
            (dict(n1_10="yes", n1_20="abs"), {("n1", "10")}, "available", 1),
            (dict(n1_10="ABSENT"), set(), "absent_marked", 0),
            (dict(n1_10="ABSENT", n1_20="ABSENT"), set(), "absent_marked", 0),
            (dict(n1_10="yes"), {("n1", "10")}, "available", 0),
            (dict(n1_10="ABSENT", n2_10="yes"), {("n2", "10")}, "absent_marked", 0),
            ({}, set(), "none", 0),
        ]:
            with self.subTest(marks=marks):
                p = rb.players_from_rows(
                    [row(1, "dps", "mage", "fire", **marks)], c["nights"], c["raids"]
                )[0]
                self.assertEqual(p.avail, expected)
                self.assertEqual(p.status["n1"], status)
                self.assertEqual(len(p.warnings), warnings)

    def test_raid_helper_absence_does_not_override_other_event(self):
        c = config()
        signups = [
            {
                "userId": "1",
                "name": "Mixed",
                "className": "Mage",
                "specName": "Fire",
                "roleName": "DPS",
            },
            {"userId": "2", "name": "Absent", "className": "Absence"},
        ]
        events = [
            {
                "id": "10",
                "title": "10 Man",
                "date": "22-12-2026",
                "signUps": [{"userId": "1", "name": "Mixed", "className": "Absence"}],
            },
            {"id": "20", "title": "20 Man", "date": "22-12-2026", "signUps": signups},
        ]
        rows, _, _ = rh.events_to_rows(events, c)
        p, absent = rb.players_from_rows(rows, c["nights"], c["raids"])
        self.assertEqual(p.avail, {("n1", "20")})
        self.assertEqual(p.marks["n1", "10"], "absent")
        self.assertEqual(len(p.warnings), 1)
        self.assertFalse(absent.avail)
        with tempfile.TemporaryDirectory() as d:
            store = ProfileStore(Path(d) / "profiles.json")
            store.observe(rows, "raid-helper", c["nights"], c["raids"])
            self.assertEqual(
                store.data["raid-helper"]["1"]["observed"],
                [dict(**{"class": "mage"}, spec="fire", role="dps")],
            )
            self.assertEqual(store.data["raid-helper"]["2"]["observed"], [])

    def test_conflicting_signup_schedulable_and_reported(self):
        c = config()
        c["solver"]["time_limit_seconds"] = 3
        c["solver"]["early_stop"]["enabled"] = False
        roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] + [("dps", "mage", "fire")] * 6
        rows = [
            row(i, r, cl, s, n1_10="yes", n1_20="ABSENT" if i == 0 else "")
            for i, (r, cl, s) in enumerate(roles)
        ]
        with tempfile.TemporaryDirectory():
            week = snapshot(rows)
            with mock.patch.object(rb, "solve", wraps=rb.solve) as shared_solve:
                result = run(
                    dict(
                        config=c,
                        snapshot=week,
                        recruits=[],
                        cross_role=True,
                    )
                )
                shared_solve.assert_called_once()
                self.assertIsNotNone(shared_solve.call_args.kwargs.get("on_progress"))
        self.assertEqual(result["metrics"]["raids"], 1)
        self.assertEqual(result["metrics"]["filled"], 10)
        player = next(p for p in result["players"] if p["player_id"] == "0")
        self.assertTrue(player["placed"])
        self.assertEqual(len(player["warnings"]), 1)
        self.assertIn(player["warnings"][0], result["report"])
        self.assertEqual(len(player["signups"]), 1)
        self.assertEqual(player["signups"][0]["raid_type"], "10")
        self.assertEqual(player["signups"][0]["signed_role"], "tank")
        self.assertIn("dps", player["signups"][0]["allowed_roles"])
        from raid_reporting import metrics, readable_report

        self.assertEqual(
            metrics(result)["Party buff points"],
            result["stats"][-1]["party_buff_points"],
        )
        self.assertIn(player["warnings"][0], readable_report(result))
        self.assertEqual(
            next(r for r in result["rosters"] if not r["cancelled"])["raid_type"], "10"
        )

    def test_offspecs_and_reset(self):
        c = config()
        for cls, spec, role, expected in [
            ("druid", "feral", "tank", "feral"),
            ("druid", "restoration", "healer", "balance"),
            ("shaman", "restoration", "healer", "elemental"),
        ]:
            p = rb.players_from_rows(
                [row(1, role, cls, spec, n1_10="yes")], c["nights"], c["raids"]
            )[0]
            self.assertEqual(p.spec_for_role("dps"), expected)
        self.assertEqual(rh.lockout_week_start(date(2026, 12, 28)), date(2026, 12, 22))
        self.assertEqual(rh.lockout_week_start(date(2026, 12, 29)), date(2026, 12, 29))

    def test_recruitment_support_roles(self):
        c = config()
        roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] + [("dps", "mage", "fire")] * 6
        roles += [
            ("tank", "paladin", "protection"),
            ("healer", "druid", "restoration"),
        ] + [("dps", "rogue", "combat")] * 6
        rows = [row(i, r, cl, s, n1_10="yes") for i, (r, cl, s) in enumerate(roles)]
        players = rb.players_from_rows(rows, c["nights"], c["raids"])
        existing = [
            dict(
                cancelled=False,
                night_key="n1",
                raid_type="10",
                run=1,
                members=[dict(player_id=str(i), role=roles[i][0]) for i in range(10)],
            )
        ]
        c["solver"]["num_workers"] = 1
        real_solver = rr.cp_model.CpSolver
        solvers = []

        def make_solver():
            solver = real_solver()
            solvers.append(solver)
            return solver

        with mock.patch.object(rr.cp_model, "CpSolver", side_effect=make_solver):
            plan = rr.calculate(players, c, existing, lambda *a, **k: None)
        self.assertTrue(solvers)
        self.assertTrue(all(solver.parameters.num_workers == 1 for solver in solvers))
        self.assertTrue(plan["minimum_proven"])
        self.assertEqual(Counter(r["role"] for r in plan["recruits"]), {"tank": 1, "healer": 1})
        self.assertTrue(all(r["availability"] == ["n1_10"] for r in plan["recruits"]))
        validate_recruits(plan["recruits"], rows)

    def test_offline_demo_and_recruitment(self):
        c = config()
        # This integration test requires a full roster, not merely any feasible
        # incumbent. Give the demo a reasonable search window on slow CPUs.
        c["solver"]["time_limit_seconds"] = 25
        c["solver"]["early_stop"].update(minimum_runtime_seconds=8, patience_seconds=5)
        q = dict(
            config=c,
            snapshot=snapshot(demo_rows()),
            recruits=[],
            cross_role=True,
        )
        result = run(q)
        self.assertEqual(result["metrics"]["raids"], 6)
        self.assertEqual(result["metrics"]["filled"], 80)
        self.assertEqual(result["metrics"]["both"], 40)
        self._check_rosters(result, c)
        editor = RosterEditor(result, q)
        # Fixed roster score and optimizer score must agree, even after early termination.
        self.assertEqual(editor.baseline["score"], round(result["stats"][-1]["score"]))
        parties = [p for p in editor.layout if editor.layout[p]]
        a = parties[0]
        b = next(p for p in parties if p[:2] == a[:2] and p != a)
        pid = editor.layout[a][0][0]
        other = editor.layout[b][0][0]
        original = editor.layout.copy()
        editor.move(pid, a, b, other)
        self.assertTrue(any(p == pid for p, _ in editor.layout[b]))
        self.assertTrue(any(p == other for p, _ in editor.layout[a]))
        edited = editor.result()
        self.assertTrue(edited["manual_edit"])
        self.assertIn("MANUALLY EDITED SCHEDULE", edited["report"])
        self._check_rosters(edited, c)
        self.assertEqual(edited["metrics"], result["metrics"])
        editor.undo()
        self.assertEqual(editor.layout, original)
        with self.assertRaises(ValueError):
            editor.move(pid, a, b)  # full target
        self.assertEqual(editor.layout, original)
        # Every demo player already raids both types; can't sneak in a repeat.
        dest = next(p for p in parties if p[0] != a[0])
        with self.assertRaises(ValueError):
            editor.move(pid, a, dest, editor.layout[dest][0][0])
        self.assertEqual(editor.layout, original)
        players = rb.players_from_rows(
            result["planning_rows"], c["nights"], c["raids"], allow_cross_role=True
        )
        plan = rr.calculate(players, c, result["rosters"], lambda *a, **k: None)
        self.assertTrue(plan["minimum_proven"])
        self.assertEqual(len(plan["recruits"]), 10)
        q["recruits"] = plan["recruits"]
        expanded = run(q)
        self.assertEqual(expanded["metrics"]["raids"], 7)
        self.assertEqual(expanded["metrics"]["filled"], 90)
        self._check_rosters(expanded, c)

    def test_manual_editor_bench_and_role_validation(self):
        c = config()
        rows = [
            row(0, "tank", "warrior", "protection", n1_10="yes"),
            row(1, "tank", "druid", "feral", n1_10="yes"),
            row(2, "healer", "priest", "holy", n1_10="yes"),
            row(3, "healer", "shaman", "restoration", n1_10="yes"),
        ]
        rows += [row(i, "dps", "mage", "fire", n1_10="yes") for i in range(4, 11)]
        rows += [row(11, "dps", "rogue", "combat", n2_10="yes")]
        roles = ["tank", "tank", "healer", "healer"] + ["dps"] * 6
        members = [dict(player_id=str(i), role=r) for i, r in enumerate(roles)]
        r = dict(
            night_key="n1",
            raid_type="10",
            run=1,
            size=10,
            cancelled=False,
            groups=[
                dict(number=1, members=members[:5]),
                dict(number=2, members=members[5:]),
            ],
        )
        e = RosterEditor(dict(rosters=[r], planning_rows=rows), dict(config=c, cross_role=True))
        a = ("n1", "10", 0)
        b = ("n1", "10", 1)
        bench = ("n1", None, None)
        self.assertEqual(e.bench("n1"), ["10"])
        e.move("10", bench, b, "5")
        self.assertIn("5", e.bench("n1"))
        self.assertNotIn("10", e.bench("n1"))
        e.change_role("0", a, "dps")
        self.assertTrue(any("missing 1 tank" in w for w in e.current["warnings"]))
        self.assertLess(e.current["score"], e.baseline["score"])
        with self.assertRaisesRegex(ValueError, "Incomplete roster"):
            e.result()
        with self.assertRaises(ValueError):
            e.change_role("10", b, "tank")
        e.undo()
        e.undo()
        self.assertEqual(e.layout, e.original_layout)
        with self.assertRaises(ValueError):
            e.move("11", ("n2", None, None), b, "5")
        self.assertEqual(e.layout, e.original_layout)

    def test_persistent_profiles_and_confirmed_offspecs(self):
        c = config()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "player_profiles.json"
            store = ProfileStore(path)
            original = row(
                5,
                "healer",
                "druid",
                "restoration",
                n1_10="yes",
                profile_id_stable="yes",
            )
            original["character"] = "Original"
            extra = row(
                6,
                "tank",
                "warrior",
                "protection",
                n1_10="yes",
                hypothetical="yes",
                profile_id_stable="yes",
            )
            fallback = row(7, "dps", "mage", "fire", n1_10="yes", profile_id_stable="no")
            store.observe([original, extra, fallback], "raid-helper", c["nights"], c["raids"])
            self.assertEqual(set(store.data["raid-helper"]), {"5"})
            store.update(
                "raid-helper",
                "5",
                label="Main",
                rank="Veteran",
                notes="Prefers healing",
                confirmed={"druid": {"healer": "restoration", "dps": "feral"}},
            )
            store = ProfileStore(path)
            later = row(5, "dps", "druid", "balance", n2_20="yes", profile_id_stable="yes")
            later["character"] = "Renamed"
            store.observe([later], "raid-helper", c["nights"], c["raids"])
            p = store.data["raid-helper"]["5"]
            self.assertEqual(p["aliases"], ["Original", "Renamed"])
            self.assertEqual(p["rank"], "Veteran")
            store.update(
                "raid-helper",
                "5",
                label=p["label"],
                notes=p["notes"],
                confirmed=p["confirmed"],
            )
            self.assertEqual(ProfileStore(path).data["raid-helper"]["5"]["rank"], "Veteran")
            self.assertEqual(len(p["observed"]), 2)
            overrides = restrict_overrides([later], "raid-helper", store.overrides("raid-helper"))
            player = rb.players_from_rows(
                [later],
                c["nights"],
                c["raids"],
                allow_cross_role=True,
                saved_offspecs=overrides,
            )[0]
            self.assertEqual(player.avail, {("n2", "20")})
            self.assertEqual(player.spec_for_role("healer"), "restoration")
            strict = rb.players_from_rows(
                [later],
                c["nights"],
                c["raids"],
                allow_cross_role=False,
                saved_offspecs=overrides,
            )[0]
            self.assertEqual(strict.allowed_roles(), ["dps"])
            support = rb.players_from_rows(
                [original], c["nights"], c["raids"], saved_offspecs=overrides
            )[0]
            self.assertEqual(support.spec_for_role("dps"), "feral")
            self.assertEqual(
                restrict_overrides([dict(later, profile_id_stable="no")], "raid-helper", overrides),
                {},
            )
            different = dict(later, **{"class": "mage", "spec": "fire"})
            self.assertEqual(
                rb.players_from_rows(
                    [different],
                    c["nights"],
                    c["raids"],
                    allow_cross_role=True,
                    saved_offspecs=overrides,
                )[0].allowed_roles(),
                ["dps"],
            )
            with self.assertRaises(ValueError):
                store.update(
                    "raid-helper",
                    "5",
                    label="",
                    rank="",
                    notes="",
                    confirmed={"mage": {"tank": "fire"}},
                )
            self.assertEqual(ProfileStore(path).data["raid-helper"]["5"]["rank"], "Veteran")
            other = ProfileStore(path)
            other.update("raid-helper", "5", label="Main", rank="Officer", notes="", confirmed={})
            with self.assertRaises(ValueError):
                store.update("raid-helper", "5", label="", rank="Old", notes="", confirmed={})
            self.assertEqual(ProfileStore(path).data["raid-helper"]["5"]["rank"], "Officer")

    def test_saved_offspec_worker_and_editor_snapshot(self):
        c = config()
        c["solver"]["time_limit_seconds"] = 5
        c["solver"]["early_stop"]["enabled"] = False
        rows = [
            row(0, "tank", "warrior", "protection", n1_10="yes"),
            row(1, "tank", "druid", "feral", n1_10="yes"),
            row(2, "healer", "priest", "holy", n1_10="yes"),
            row(3, "dps", "shaman", "elemental", n1_10="yes"),
        ]
        rows += [row(i, "dps", "mage", "fire", n1_10="yes") for i in range(4, 10)]
        with tempfile.TemporaryDirectory():
            week = snapshot(rows)
            overrides = {"3": {"shaman": {"healer": "restoration"}}}
            q = dict(
                config=c,
                snapshot=week,
                recruits=[],
                cross_role=True,
                saved_offspecs=overrides,
            )
            result = run(q)
            self.assertEqual(result["planning_offspecs"], overrides)
            roster = next(r for r in result["rosters"] if not r["cancelled"])
            self.assertFalse(any(roster["shortages"].values()))
            self.assertEqual(
                next(p for p in roster["members"] if p["player_id"] == "3")["role"],
                "healer",
            )
            editor = RosterEditor(result, dict(q, saved_offspecs={}))
            party = next(k for k, v in editor.layout.items() if any(pid == "3" for pid, _ in v))
            self.assertIn("healer", editor.roles("3", party))
            self.assertEqual(editor.result()["planning_offspecs"], overrides)

    def _check_rosters(self, result, c):
        players = {
            p.name: p
            for p in rb.players_from_rows(
                result["planning_rows"], c["nights"], c["raids"], allow_cross_role=True
            )
        }
        nights, types = set(), set()
        for roster in result["rosters"]:
            if roster["cancelled"]:
                continue
            n, t = roster["night_key"], roster["raid_type"]
            self.assertFalse(any(roster["shortages"].values()))
            for member in roster["members"]:
                uid = member["player_id"]
                self.assertIn((n, t), players[uid].avail)
                self.assertNotIn((uid, n), nights)
                self.assertNotIn((uid, t), types)
                self.assertIn(member["role"], players[uid].for_event(n, t).allowed_roles())
                nights.add((uid, n))
                types.add((uid, t))


class ReadableReporting(unittest.TestCase):
    def snapshot(self):
        rules = config()

        def member(pid, role="dps"):
            return dict(
                player_id=pid,
                name="P" + pid,
                role=role,
                cls="Mage",
                spec="Fire",
                signup_status="available",
            )

        def person(pid, placed=False, both_possible=False, signups=(), low=False):
            return dict(
                player_id=pid,
                name="P" + pid,
                eligible=True,
                placed=placed,
                both=False,
                both_possible=both_possible,
                signups=list(signups),
                low_priority=low,
            )

        def signup(n, r, role="dps", status="available"):
            return dict(night_key=n, raid_type=r, allowed_roles=[role], status=status)

        def raid(n, r, size, members, **extra):
            return dict(
                night=rules["nights"][n],
                night_key=n,
                raid_type=r,
                run=1,
                name=rules["raids"][r]["name"],
                size=size,
                members=members,
                cancelled=False,
                score=20,
                **extra,
            )

        full = raid(
            "n1",
            "10",
            2,
            [member("1"), member("2")],
            groups=[dict(number=1, members=[member("1"), member("2")], buff_points=7)],
        )
        other = raid("n2", "10", 2, [member("3"), member("4")])
        draft = raid(
            "n2",
            "20",
            20,
            [],
            incomplete=True,
            draft_members=[member("5")],
            shortages={"tank": 2, "healer": 4},
        )
        draft["cancelled"] = True
        return dict(
            rosters=[full, other, draft],
            players=[
                person(
                    "1",
                    True,
                    True,
                    [signup("n1", "10"), signup("n2", "10"), signup("n2", "20")],
                ),
                person("2", True, False, [signup("n1", "10"), signup("n1", "20")]),
                person("3", True),
                person("4", True),
                person("5", False, False, [signup("n1", "10", status="bench")], low=True),
            ],
            metrics={"raids": 2, "filled": 4},
            night_names=rules["nights"],
            raid_rules=rules["raids"],
            scoring_context={"weights": rules["weights"]},
            relationship_summary={
                "details": [dict(kind="friend", shared=0, both_placed=True, names=["P1", "P3"])]
            },
            report="original technical output",
        )

    def test_report_and_known_blockers(self):
        import raid_reporting as rp

        data = self.snapshot()
        report = rp.readable_report(data)
        self.assertIn("2 raids running", report)
        self.assertIn("draft 1/20", report)
        self.assertNotIn("weekly lockout", report)
        self.assertIn("No running raid", report)
        self.assertIn("All running groups are full", report)
        self.assertIn("Signed up as bench", report)
        self.assertIn("Low-priority profile", report)
        self.assertIn("exact selection trade-off is not proven", report)
        self.assertIn("P1 / P3: Prefer together — Not together", report)
        self.assertEqual(rp.metrics(data)["Party buff points"], 7)
        self.assertEqual(rp.metrics(data)["Filled seats"], 4)

    def test_placement_explanations_ignore_alternate_nights_for_completed_type(self):
        import raid_reporting as rp

        data = self.snapshot()
        player = data["players"][1]
        player["signups"].append(dict(player["signups"][0], night_key="n2"))
        lines = rp.explanation_lines(data)
        self.assertFalse(any(line.startswith("P2 —") for line in lines))
        # P1 missed a different type; do not complain about its second Barrow signup.
        self.assertTrue(any(line.startswith("P1 —") for line in lines))
        self.assertFalse(any("Night 2 (Sun) — Barrow Deeps" in line for line in lines))
        self.assertTrue(any("Hyjal Summit" in line and "No running raid" in line for line in lines))

    def test_same_night_and_open_role_blockers(self):
        import raid_reporting as rp

        data = self.snapshot()
        player = data["players"][1]
        self.assertIn(
            "Already scheduled",
            rp.missed_raid_explanations(data, player, rp.assignments(data))[0],
        )
        r = data["rosters"][0]
        r["size"] = 3
        r["shortages"] = {"tank": 1}
        self.assertIn(
            "reserved for required roles",
            rp.missed_raid_explanations(data, data["players"][-1], rp.assignments(data))[0],
        )

    def test_comparison_counts_and_different_settings(self):
        import copy

        import raid_reporting as rp

        before = self.snapshot()
        after = copy.deepcopy(before)
        after["rosters"][0]["members"].pop(0)
        after["players"][0]["placed"] = False
        after["scoring_context"]["weights"]["buff_base"] += 1
        after["manual_edit"] = True
        report = rp.comparison_report(before, after)
        self.assertIn("Filled seats: 4 → 3 (-1)", report)
        self.assertIn("Different players placed: 4 → 3 (-1)", report)
        self.assertIn("Scoring settings changed", report)
        self.assertIn("Current:  Not rostered", report)
        self.assertIn(
            "Save the current schedule as a baseline",
            rp.comparison_report(None, before),
        )
        self.assertIn("No player assignments changed", rp.comparison_report(before, before))

    def test_baseline_saved_as_independent_copy(self):
        from raid_gui import RaidApp

        app = mock.Mock()
        app.roster_baseline = None
        app.running = False
        app.result = self.snapshot()
        RaidApp.save_baseline(app)
        app.result["players"][0]["name"] = "Changed"
        self.assertEqual(app.roster_baseline["players"][0]["name"], "P1")
        RaidApp.clear_baseline(app)
        self.assertIsNone(app.roster_baseline)

    def test_event_specific_role_options(self):
        cfg = config()
        rows = [
            row(
                "1",
                "tank",
                "warrior",
                "protection",
                n1_10="yes",
                n2_20="yes",
                n2_20_role="dps",
                n2_20_spec="arms",
            )
        ]
        players = rb.players_from_rows(rows, cfg["nights"], cfg["raids"], allow_cross_role=True)
        self.assertEqual(players[0].for_event("n2", "20").role, "dps")
        self.assertIn("tank", players[0].for_event("n2", "20").allowed_roles())


class TeamFixture:
    """Two-night schedule builder shared by the team roster tests."""

    TUESDAY, SUNDAY = "2026-12-22", "2026-12-27"
    ROLES = [
        ("tank", "warrior", "protection"),
        ("tank", "druid", "feral"),
        ("healer", "priest", "holy"),
        ("healer", "shaman", "restoration"),
    ] + [("dps", "mage", "fire")] * 6

    def setUp(self):
        import raid_team

        self.team = raid_team
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = raid_team.TeamRepo(raid_team.FolderStore(self.tmp / "shared"))
        self.week = self.TUESDAY

    def build(self, sunday=True, drop=()):
        """A Tuesday 10-man (plus a bench player) and optionally a Sunday 10-man."""
        c = config()
        rows, rosters = [], []
        for night, prefix, active in (("n1", "t", True), ("n2", "s", sunday)):
            members = []
            for i, (role, cls, spec) in enumerate(self.ROLES):
                pid = f"{prefix}{i}"
                if pid in drop:
                    continue
                # Without the Sunday raid open, only its DPS are signed, so it stays unviable.
                signed = active or role == "dps" or night == "n1"
                rows.append(row(pid, role, cls, spec, **({f"{night}_10": "yes"} if signed else {})))
                members.append(dict(player_id=pid, role=role))
            if active:
                rosters.append(
                    dict(
                        night_key=night,
                        raid_type="10",
                        run=1,
                        size=10,
                        cancelled=False,
                        groups=[
                            dict(number=1, members=members[:5]),
                            dict(number=2, members=members[5:]),
                        ],
                    )
                )
        rows.append(row("x", "dps", "mage", "fire", n1_10="yes"))
        sources = {"n1_10": dict(event_id="1", date=self.TUESDAY)}
        sources["n2_10"] = dict(event_id="2", date=self.SUNDAY)
        result = dict(
            rosters=rosters,
            planning_rows=rows,
            event_sources=sources,
            profile_source="raid-helper",
            metrics=dict(
                raids=len(rosters),
                filled=10 * len(rosters),
                capacity=10 * len(rosters),
                placed=10 * len(rosters),
                eligible=10 * len(rosters),
                both=0,
                both_possible=0,
            ),
        )
        return RosterEditor(result, dict(config=c, cross_role=True))

    def swap_in_bench(self, editor):
        party = next(k for k, v in editor.layout.items() if ("t5", "dps") in v)
        editor.move("x", ("n1", None, None), party, swap_pid="t5")

    def seats(self, editor):
        return {k: sorted(v) for k, v in editor.layout.items()}


class TeamRosterSharing(TeamFixture, unittest.TestCase):
    """Proposals shared through a common folder, then imported into another editor."""

    def test_diff_rosters_classifies_every_kind_of_change(self):
        t = self.team
        author = self.build()
        before = t.build_proposal(author, "A")
        cfg = author.cfg
        same = t.diff_rosters(before, before, cfg)
        self.assertEqual([same["counts"][k] for k in t.CHANGE_ORDER], [0, 0, 0, 0])
        self.assertEqual(same["players"], [])
        self.swap_in_bench(author)
        swapped = t.diff_rosters(before, t.build_proposal(author, "B"), cfg)
        self.assertEqual((swapped["counts"]["new"], swapped["counts"]["dropped"]), (1, 1))
        kinds = {p["name"]: p["kind"] for p in swapped["players"]}
        self.assertEqual(sorted(kinds.values()), ["dropped", "new"])
        states = [c["state"] for _, parties in swapped["raids"] for _, cs in parties for c in cs]
        self.assertEqual((states.count("in"), states.count("out")), (1, 1))
        self.assertEqual(swapped["score"][0], before["score"])
        # Hand-made edits: another party, another role, another night.
        edited = deepcopy(before)
        rows = edited["roster"]
        mover = next(
            r for r in rows if r["night"] == "n1" and r["party"] == 1 and r["role"] == "dps"
        )
        mover["party"] = 2
        healer = next(r for r in rows if r["role"] == "healer")
        healer["role"] = "dps"
        other = next(
            r
            for r in rows
            if r["night"] == "n1"
            and r["player_id"] not in (mover["player_id"], healer["player_id"])
        )
        other["night"], other["raid_type"] = "n2", rows[-1]["raid_type"]
        d = t.diff_rosters(before, edited, cfg)
        by_name = {p["name"]: p for p in d["players"]}
        self.assertEqual(by_name[mover["name"]]["kind"], "adjusted")
        self.assertEqual(by_name[healer["name"]]["kind"], "adjusted")
        self.assertEqual(by_name[other["name"]]["kind"], "moved")
        self.assertIn("party 2", by_name[mover["name"]]["after"])
        self.assertIn("party 1", by_name[mover["name"]]["before"])
        notes = [
            c["note"]
            for _, parties in d["raids"]
            for _, cs in parties
            for c in cs
            if c["state"] == "role"
        ]
        self.assertEqual(notes, ["healer to dps"])

    def test_settings_survive_restart_and_damage(self):
        path = self.tmp / "settings.json"
        blank = dict(name="", backend="folder", folder="", repo="", branch="", token="")
        self.assertEqual(self.team.load_settings(path), blank)
        self.team.save_settings("  Ceredwyn ", "C:/Shared", path)
        self.assertEqual(
            self.team.load_settings(path), dict(blank, name="Ceredwyn", folder="C:/Shared")
        )
        self.team.save_settings(
            "Sun", "", path, backend="github", repo=" me/rosters/", token=" tok ", branch="main"
        )
        saved = self.team.load_settings(path)
        self.assertEqual(
            (saved["backend"], saved["repo"], saved["token"], saved["branch"]),
            ("github", "me/rosters", "tok", "main"),
        )
        path.write_text("{ not json")
        self.assertEqual(self.team.load_settings(path), blank)
        path.write_text("[1, 2]")
        self.assertEqual(self.team.load_settings(path), blank)
        path.write_text(json.dumps(dict(name="x", backend="ftp")))
        self.assertEqual(self.team.load_settings(path)["backend"], "folder")
        with self.assertRaises(self.team.TeamError):
            self.team.save_settings("x" * 100, "C:/Shared", path)

    def test_configured_means_name_and_a_place_for_files(self):
        t = self.team
        self.assertFalse(t.is_configured(dict(name="", backend="folder", folder="x")))
        self.assertFalse(t.is_configured(dict(name="a", backend="folder", folder="")))
        self.assertTrue(t.is_configured(dict(name="a", backend="folder", folder="x")))
        self.assertFalse(t.is_configured(dict(name="a", backend="github", repo="o/r", token="")))
        self.assertTrue(t.is_configured(dict(name="a", backend="github", repo="o/r", token="t")))
        self.assertIn("o/r", t.describe(dict(backend="github", repo="o/r")))

    def test_team_code_round_trip_and_rejects_damage(self):
        t = self.team
        code = t.make_team_code("guild/rosters", "github_pat_ABC", "main")
        self.assertTrue(code.startswith("RBTEAM1:"))
        self.assertEqual(
            t.parse_team_code("  " + code[:20] + "\n" + code[20:] + " "),  # pasted with breaks
            dict(repo="guild/rosters", token="github_pat_ABC", branch="main"),
        )
        for bad in ("", "hello", "RBTEAM1:", "RBTEAM1:!!!", t.make_team_code("nope", "t")):
            with self.assertRaises(t.TeamError, msg=bad):
                t.parse_team_code(bad)

    def test_store_never_overwrites_and_rejects_escapes(self):
        store = self.team.FolderStore(self.tmp / "shared")
        first = store.create("a/one.json", b"1")
        with self.assertRaises(FileExistsError):
            store.create("a/one.json", b"2")
        self.assertEqual(store.read(first), b"1")
        self.assertEqual(store.create("a/one.json", b"3", unique=True), "a/one-2.json")
        self.assertEqual(store.create("a/one.json", b"4", unique=True), "a/one-3.json")
        for bad in ("../x.json", "a/../../x.json", "a\\b.json", "C:/x.json", "/etc/x"):
            with self.assertRaises(self.team.TeamError, msg=bad):
                store.create(bad, b"x")
        (self.tmp / "shared" / "a" / ".hidden.json").write_bytes(b"x")
        (self.tmp / "shared" / "a" / "half.json.part").write_bytes(b"x")
        self.assertEqual(store.listdir("a"), ["one-2.json", "one-3.json", "one.json"])
        self.assertEqual(store.listdir("missing"), [])
        self.assertEqual(list((self.tmp / "shared" / "a").glob(".tmp-*")), [])

    def test_missing_or_unusable_folder_gives_plain_message(self):
        with self.assertRaises(self.team.TeamError):
            self.team.open_repo(dict(folder=""))
        with self.assertRaises(self.team.TeamError):
            self.team.open_repo(dict(folder=str(self.tmp / "not-there" / "deep")))

    def test_saved_proposal_round_trips_exactly(self):
        author = self.build()
        self.swap_in_bench(author)
        name = self.team.save_proposal(self.repo, author, "Ceredwyn", "bench x in")
        self.assertTrue((self.tmp / "shared" / "weeks" / self.week / "week.json").is_file())
        doc = self.repo.load_proposal(self.week, name)
        self.assertEqual(
            (doc["author"], doc["note"], doc["week"]), ("Ceredwyn", "bench x in", self.week)
        )
        self.assertTrue(doc["complete"])
        other = self.build()
        report = self.team.import_proposal(other, doc, name)
        self.assertEqual((report["placed"], report["total"]), (20, 20))
        self.assertFalse(report["structure_changed"] or report["signups_changed"])
        self.assertEqual(report["notes"], [])
        self.assertEqual(self.seats(other), self.seats(author))
        self.assertEqual(other.current["score"], author.current["score"])
        self.assertEqual(other.team_parent, name)
        other.undo()  # one undoable step back to the local schedule
        self.assertEqual(self.seats(other), self.seats(self.build()))

    def test_listing_is_newest_first_and_survives_bad_files(self):
        editor = self.build()
        early = self.team.utc_now()
        a = self.team.save_proposal(self.repo, editor, "Ann", "", now=early)
        later = early.replace(minute=(early.minute + 1) % 60) if early.minute < 59 else early
        b = self.team.save_proposal(self.repo, editor, "Bob", "", parent=a, now=later)
        folder = self.tmp / "shared" / "weeks" / self.week / "proposals"
        (folder / "broken.json").write_text("{ nope")
        (folder / "wrong.json").write_text(json.dumps(dict(kind="something-else")))
        (folder / "huge.json").write_bytes(b" " * 2_100_000)
        found, problems = self.repo.proposals(self.week)
        self.assertEqual(sorted(p["name"] for p in found), sorted([a, b]))
        self.assertEqual(len(problems), 3)
        self.assertEqual(
            found[0]["doc"]["author"], "Bob" if later > early else found[0]["doc"]["author"]
        )

    def test_two_saves_in_the_same_minute_both_survive(self):
        editor = self.build()
        now = self.team.utc_now()
        names = {
            self.team.save_proposal(self.repo, editor, "Ann", "same", now=now) for _ in range(3)
        }
        self.assertEqual(len(names), 3)
        self.assertEqual(len(self.repo.proposals(self.week)[0]), 3)

    def test_final_log_latest_wins_and_can_be_cleared(self):
        editor = self.build()
        a = self.team.save_proposal(self.repo, editor, "Ann", "one")
        b = self.team.save_proposal(self.repo, editor, "Bob", "two")
        self.assertIsNone(self.repo.current_final(self.week))
        self.repo.set_final(self.week, a, "Ann")
        self.assertEqual(self.repo.current_final(self.week)["proposal"], a)
        self.repo.set_final(self.week, b, "Bob")
        self.assertEqual(self.repo.current_final(self.week)["proposal"], b)
        self.repo.set_final(self.week, None, "Ann")  # same second as the line above
        self.assertIsNone(self.repo.current_final(self.week))
        self.repo.set_final(self.week, a, "Ann")
        self.assertEqual(self.repo.current_final(self.week)["proposal"], a)
        self.assertEqual(len(self.repo.finals(self.week)[0]), 4)  # history is kept
        with self.assertRaises(self.team.TeamError):
            self.repo.set_final(self.week, "missing.json", "Ann")
        with self.assertRaises(self.team.TeamError):
            self.repo.set_final(self.week, a, "  ")

    def test_player_no_longer_signed_up_is_left_open_with_a_note(self):
        author = self.build()
        name = self.team.save_proposal(self.repo, author, "Ann")
        doc = self.repo.load_proposal(self.week, name)
        for dropped, text in (("t3", "not in the loaded signups"),):
            other = self.build(drop=(dropped,))
            report = self.team.import_proposal(other, doc, name)
            self.assertEqual(report["placed"], 19)
            self.assertTrue(report["signups_changed"])
            self.assertEqual(len(report["notes"]), 1)
            self.assertIn(text, report["notes"][0])
            self.assertFalse(any(pid == dropped for v in other.layout.values() for pid, _ in v))

    def test_different_raids_become_the_new_starting_point(self):
        author = self.build(sunday=True)
        name = self.team.save_proposal(self.repo, author, "Ann")
        doc = self.repo.load_proposal(self.week, name)
        other = self.build(sunday=False)
        self.assertEqual(len(other.active), 1)
        report = self.team.import_proposal(other, doc, name)
        self.assertTrue(report["structure_changed"])
        self.assertEqual((report["placed"], report["total"]), (16, 20))
        self.assertEqual(len(report["notes"]), 4)  # Sunday tanks and healers never signed up
        self.assertTrue(all("no longer signed up" in n for n in report["notes"]))
        self.assertEqual(len(other.active), 2)
        self.assertEqual(other.team_parent, name)
        sunday = [k for k in other.layout if k[0] == "n2"]
        self.assertEqual(sum(len(other.layout[k]) for k in sunday), 6)
        before = self.seats(other)
        other.reset()  # back to the imported roster, not to the old schedule
        self.assertEqual(self.seats(other), before)
        other.undo()
        self.assertEqual(self.seats(other), before)

    def test_proposal_for_raids_the_signups_cannot_open_is_refused(self):
        author = self.build()
        doc = self.team.build_proposal(author, "Ann")
        doc["roster"][0]["run"] = 5
        other = self.build()
        with self.assertRaisesRegex(self.team.TeamError, "cannot open"):
            self.team.import_proposal(other, doc)
        self.assertEqual(self.seats(other), self.seats(self.build()))

    def test_week_needs_dated_events(self):
        editor = self.build()
        editor.original["event_sources"] = {}
        with self.assertRaises(self.team.TeamError):
            self.team.save_proposal(self.repo, editor, "Ann")
        self.assertFalse((self.tmp / "shared" / "weeks").exists())

    def test_roster_changes_name_who_moved(self):
        a = self.build()
        base = self.team.build_proposal(a, "Ann")
        b = self.build()
        party = next(k for k, v in b.layout.items() if ("t5", "dps") in v)
        b.move("x", ("n1", None, None), party, swap_pid="t5")
        moved = self.team.build_proposal(b, "Bob")
        changes = self.team.roster_changes(moved, base)
        self.assertEqual(sorted(who for who, _, _ in changes), ["Pt5", "Px"])
        self.assertEqual(self.team.roster_changes(base, base), [])


class TeamRosterPugs(TeamFixture, unittest.TestCase):
    """PUGs exist only in one officer's list, so a shared roster has to bring them along."""

    def with_pug(self, name, cls, spec, **build):
        """The usual schedule with one PUG in place of player t9."""
        base = self.build(**build)
        result, pug = deepcopy(base.original), dict(name=name, role="dps", spec=spec)
        pug.update({"class": cls}, availability=["n1_10"])
        rows = [r for r in result["planning_rows"] if r["player"] != "t9"]
        result["planning_rows"] = validate_recruits([pug], rows)
        for group in result["rosters"][0]["groups"]:
            for m in group["members"]:
                if m["player_id"] == "t9":
                    m["player_id"] = "gui-extra-1"
        return RosterEditor(result, dict(base.request, recruits=[pug]))

    def load(self, mine, doc):
        result, request, doc = self.team.with_pugs(mine.original, mine.request, doc)
        editor = RosterEditor(result, request)
        report = self.team.import_proposal(editor, doc)
        return editor, request, report

    def names(self, editor):
        return {e["name"] for e in self.team.roster_entries(editor)}

    def test_pug_is_added_where_it_is_unknown(self):
        doc = self.team.build_proposal(self.with_pug("Alice", "rogue", "combat"), "Ann")
        mine = self.build()
        before = deepcopy(mine.original)
        editor, request, report = self.load(mine, doc)
        self.assertEqual((report["placed"], report["notes"]), (20, []))
        self.assertIn("Alice", self.names(editor))
        self.assertEqual(
            request["recruits"],
            [
                {
                    "name": "Alice",
                    "class": "rogue",
                    "spec": "combat",
                    "role": "dps",
                    "availability": ["n1_10"],
                }
            ],
        )
        self.assertTrue(editor.result(headline="x")["metrics"]["raids"])
        self.assertEqual(mine.original, before)
        self.assertNotIn("recruits", mine.request)

    def test_a_different_local_pug_is_never_seated_instead(self):
        doc = self.team.build_proposal(self.with_pug("Alice", "rogue", "combat"), "Ann")
        editor, request, report = self.load(self.with_pug("Zed", "warlock", "affliction"), doc)
        self.assertEqual(report["notes"], [])
        self.assertIn("Alice", self.names(editor))
        self.assertNotIn("Zed", self.names(editor))
        self.assertEqual([r["name"] for r in request["recruits"]], ["Zed", "Alice"])

    def test_the_same_pug_is_reused(self):
        doc = self.team.build_proposal(self.with_pug("Alice", "rogue", "combat"), "Ann")
        mine = self.with_pug("alice", "rogue", "combat")
        editor, request, _ = self.load(mine, doc)
        self.assertEqual(len(editor.rows), len(mine.rows))
        self.assertEqual(len(request["recruits"]), 1)

    def test_same_name_as_someone_else_gets_a_number(self):
        doc = self.team.build_proposal(self.with_pug("Alice", "rogue", "combat"), "Ann")
        editor, request, _ = self.load(self.with_pug("Alice", "warlock", "affliction"), doc)
        self.assertEqual([r["name"] for r in request["recruits"]], ["Alice", "Alice 2"])
        self.assertIn("Alice 2", self.names(editor))

    def test_rosters_without_pugs_pass_through_untouched(self):
        mine = self.build()
        doc = self.team.build_proposal(mine, "Ann")
        result, request, same = self.team.with_pugs(mine.original, mine.request, doc)
        self.assertIs(result, mine.original)
        self.assertIs(request, mine.request)
        self.assertIs(same, doc)

    def test_pugs_do_not_count_as_signups(self):
        plain = self.build(drop=("t9",)).rows
        pug = self.with_pug("Alice", "rogue", "combat")
        self.assertEqual(
            self.team.signup_fingerprint(plain, pug.cfg),
            self.team.signup_fingerprint(pug.rows, pug.cfg),
        )
        info = self.team.build_week_info(pug, "Ann")
        self.assertFalse([r for r in info["signups"] if r.get("hypothetical")])

    def test_old_week_files_with_pugs_load_without_them(self):
        from raid_gui_worker import load_signup_rows

        rows = self.with_pug("Alice", "rogue", "combat").rows
        loaded = load_signup_rows(dict(config=config(), snapshot=snapshot(rows)))[0]
        self.assertEqual(len(loaded), len(rows) - 1)

    def test_comparison_tells_different_pugs_apart(self):
        a = self.team.build_proposal(self.with_pug("Alice", "rogue", "combat"), "Ann")
        z = self.team.build_proposal(self.with_pug("Zed", "warlock", "affliction"), "Zoe")
        diff = self.team.diff_rosters(a, z, config())
        self.assertEqual((diff["counts"]["new"], diff["counts"]["dropped"]), (1, 1))
        self.assertEqual(len(self.team.roster_changes(a, z)), 2)

    def test_roster_loads_although_new_signups_could_open_another_raid(self):
        doc = self.team.build_proposal(self.build(sunday=False), "Ann")
        both = self.build(sunday=True)
        base = dict(both.original, rosters=[], signups_only=True)
        editor = RosterEditor(base, both.request)
        report = self.team.import_proposal(editor, doc)
        self.assertEqual(report["notes"], [])
        self.assertIn("could fill this raid too", " ".join(report["unopened"]))
        installed = editor.result(headline="x")
        self.assertEqual(installed["metrics"]["raids"], 1)
        # It can be opened and edited again, too.
        again = RosterEditor(installed, both.request)
        self.swap_in_bench(again)
        again.result()

    def test_manual_edits_still_may_not_free_up_another_raid(self):
        ed = self.build(sunday=False)
        self.assertEqual(ed.accepted_unopened, set())
        ed.accepted_unopened = set()
        with mock.patch.object(ed, "viable_unopened", return_value={("n1", "20")}):
            self.assertIn("unopened raid", " ".join(ed.structural_issues(ed.layout)))


class TeamRosterDialogs(TeamFixture, unittest.TestCase):
    """The Team rosters window and the editor buttons, driven like a user would."""

    def setUp(self):
        super().setUp()
        try:
            import tkinter as tk

            from raid_gui import RaidApp
        except ImportError as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"No graphical display: {e}")
        self.addCleanup(self.close_root)
        self.errors = []
        self.root.report_callback_exception = lambda *error: self.errors.append(error)
        store = ProfileStore(self.tmp / "profiles.json")
        with mock.patch("raid_gui.ProfileStore", return_value=store):
            self.app = RaidApp(self.root)
        self.settings_path = self.tmp / "team_settings.json"
        patch = mock.patch.object(self.team, "SETTINGS_PATH", self.settings_path)
        patch.start()
        self.addCleanup(patch.stop)
        self.author = self.build()
        self.app.result = self.author.original
        self.app.last_successful_request = self.author.request
        for name in ("showinfo", "showwarning", "showerror"):
            patch = mock.patch(f"raid_team_ui.messagebox.{name}")
            setattr(self, name, patch.start())
            self.addCleanup(patch.stop)
        patch = mock.patch("raid_editor_ui.messagebox.showinfo")
        self.editor_info = patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch("raid_team_ui.messagebox.askyesno", return_value=True)
        self.askyesno = patch.start()
        self.addCleanup(patch.stop)
        # Team files are read in a thread; here the answer arrives at once. The thread
        # itself is covered by the tests that put real_background back.
        import raid_team_ui

        self.real_background = raid_team_ui.run_in_background
        patch = mock.patch("raid_team_ui.run_in_background", self.immediately)
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch("raid_team_ui.review_changes", return_value=True)
        self.review = patch.start()
        self.addCleanup(patch.stop)

    def immediately(self, window, work, done):
        try:
            result, error = work(), None
        except (ValueError, OSError) as e:
            result, error = None, str(e)
        done(result, error)

    def close_root(self):
        for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.tk.call("after", "cancel", job)
        self.root.destroy()

    def settle(self):
        self.root.update_idletasks()
        self.root.update()

    def configure(self):
        (self.tmp / "shared").mkdir(exist_ok=True)
        self.team.save_settings("Ceredwyn", str(self.tmp / "shared"))

    def press(self, window_title, button_text, entry_text=None):
        """Click a button in the modal dialog that is about to open."""
        import tkinter as tk
        from tkinter import ttk

        def walk(w):
            for child in w.winfo_children():
                yield child
                yield from walk(child)

        def go():
            for top in (w for w in walk(self.root) if isinstance(w, tk.Toplevel)):
                if top.title() != window_title:
                    continue
                if entry_text is not None:
                    entry = next(w for w in walk(top) if isinstance(w, ttk.Entry))
                    entry.insert(0, entry_text)
                button = next(
                    w
                    for w in walk(top)
                    if isinstance(w, ttk.Button) and w.cget("text") == button_text
                )
                button.invoke()
                return
            self.root.after(50, go)

        self.root.after(50, go)

    def test_dialog_explains_missing_setup(self):
        from raid_team_ui import TeamDialog

        dialog = TeamDialog(self.app)
        self.settle()
        self.assertIn("Settings", dialog.status.get())
        self.assertTrue(dialog.import_button.instate(["disabled"]))
        self.assertTrue(dialog.final_button.instate(["disabled"]))
        self.assertFalse(dialog.save_button.instate(["disabled"]))
        self.configure()
        self.app.result = dict(self.app.result, event_sources={})
        dialog.refresh()
        self.assertIn("dated Raid-Helper events", dialog.status.get())
        self.assertTrue(dialog.save_button.instate(["disabled"]))
        self.assertEqual(self.errors, [])

    def test_save_list_final_and_clear_through_the_window(self):
        from raid_team_ui import TeamDialog

        self.configure()
        dialog = TeamDialog(self.app)
        self.assertEqual(dialog.tree.get_children(), ())
        self.press("Save proposal", "Save proposal", "first try")
        dialog.save_current()
        self.settle()
        self.assertEqual(len(dialog.tree.get_children()), 1)
        first = dialog.tree.get_children()[0]
        self.assertEqual(dialog.tree.selection(), (first,))
        self.assertIn("first try", dialog.tree.item(first, "values")[3])
        self.assertIn("first try", dialog.detail.get("1.0", "end"))
        self.press("Save proposal", "Save proposal", "second try")
        dialog.save_current()
        self.assertEqual(len(dialog.tree.get_children()), 2)
        self.assertEqual(dialog.tree.get_children()[0], dialog.tree.selection()[0])
        dialog.tree.selection_set(first)
        dialog.mark_final()
        self.settle()
        self.assertEqual(self.team.load_settings()["name"], "Ceredwyn")
        self.assertIn("FINAL", dialog.tree.item(first, "values")[3])
        self.assertIn("FINAL roster", dialog.detail.get("1.0", "end"))
        other = next(i for i in dialog.tree.get_children() if i != first)
        dialog.tree.selection_set(other)
        self.settle()
        self.assertIn("final roster is a different proposal", dialog.detail.get("1.0", "end"))
        self.assertIn("Same raids", dialog.detail.get("1.0", "end"))
        self.assertFalse(dialog.clear_button.instate(["disabled"]))
        dialog.clear_final()
        self.assertNotIn("FINAL", dialog.tree.item(first, "values")[3])
        self.assertTrue(dialog.clear_button.instate(["disabled"]))
        import traceback

        self.assertEqual([traceback.format_exception(*e)[-4:] for e in self.errors], [])
        self.showerror.assert_not_called()

    def test_settings_window_saves_and_validates(self):
        from raid_team_ui import edit_settings

        self.press("Team settings", "Save")  # nothing entered yet
        self.root.after(200, lambda: None)
        saved = []

        def fill_and_save():
            import tkinter as tk
            from tkinter import ttk

            top = next(
                w
                for w in self.root.winfo_children()
                if isinstance(w, tk.Toplevel) and w.title() == "Team settings"
            )
            entries = [
                w for f in top.winfo_children() for w in self._walk(f) if isinstance(w, ttk.Entry)
            ]
            entries[0].insert(0, "Sun")
            entries[1].insert(0, str(self.tmp / "folder"))
            next(
                w for w in self._walk(top) if isinstance(w, ttk.Button) and w.cget("text") == "Save"
            ).invoke()

        self.root.after(400, fill_and_save)
        saved.append(edit_settings(self.root))
        self.assertTrue(self.showwarning.called)  # the empty first click was refused
        self.assertEqual(saved[0]["name"], "Sun")
        self.assertEqual(self.team.load_settings()["name"], "Sun")

    def test_settings_window_github_code_fills_fields_and_saves(self):
        import tkinter as tk
        from tkinter import ttk

        from raid_team_ui import edit_settings

        code = self.team.make_team_code("guild/rosters", "tok123", "main")

        def drive():
            top = next(
                w
                for w in self.root.winfo_children()
                if isinstance(w, tk.Toplevel) and w.title() == "Team settings"
            )
            radios = [w for w in self._walk(top) if isinstance(w, ttk.Radiobutton)]
            next(r for r in radios if "GitHub" in r.cget("text")).invoke()
            top.update()
            entries = [w for w in self._walk(top) if isinstance(w, ttk.Entry)]
            entries[0].insert(0, "Sun")
            team_code = next(e for e in entries if e.winfo_ismapped() and e is not entries[0])
            team_code.insert(0, code)
            next(
                w
                for w in self._walk(top)
                if isinstance(w, ttk.Button) and w.cget("text") == "Apply code"
            ).invoke()
            next(
                w for w in self._walk(top) if isinstance(w, ttk.Button) and w.cget("text") == "Save"
            ).invoke()

        self.root.after(300, drive)
        with mock.patch.object(self.team, "open_repo", side_effect=self.team.TeamError("offline")):
            saved = edit_settings(self.root)
        self.assertEqual(
            (saved["backend"], saved["repo"], saved["token"], saved["branch"]),
            ("github", "guild/rosters", "tok123", "main"),
        )
        self.assertTrue(self.showwarning.called)  # saved anyway, with a warning
        self.assertEqual(self.team.load_settings()["repo"], "guild/rosters")
        self.assertTrue(self.team.is_configured(self.team.load_settings()))

    def _walk(self, w):
        for child in w.winfo_children():
            yield child
            yield from self._walk(child)

    def test_load_as_schedule_installs_a_full_result(self):
        from raid_team_ui import TeamDialog
        from raid_visual_editor_ui import VisualRosterEditorDialog

        self.configure()
        repo = self.team.open_repo(self.team.load_settings())
        self.swap_in_bench(self.author)
        name = self.team.save_proposal(repo, self.author, "Ann", "swap x")
        self.app.result = self.build().original  # the officer's own, different schedule
        self.app.last_successful_request = self.author.request
        dialog = TeamDialog(self.app)
        self.review.return_value = False
        dialog.import_selected()
        self.assertTrue(dialog.window.winfo_exists())  # declined: nothing changes
        self.assertNotIn("team_source", self.app.result)
        self.assertIsNone(self.app.last_changes)
        self.review.return_value = True
        dialog.import_selected()
        self.settle()
        after_doc = self.review.call_args.args[3]  # what the officer was shown
        self.assertEqual(after_doc["author"], "Ann")
        self.assertEqual(self.review.call_args.args[-1], "Load as schedule")
        self.assertIsNotNone(self.app.last_changes)
        self.askyesno.assert_not_called()  # the changes window replaced the plain question
        self.assertFalse(dialog.window.winfo_exists())
        result = self.app.result
        self.assertEqual(result["team_source"]["proposal"], name)
        self.assertEqual(result["team_source"]["author"], "Ann")
        self.assertIn("TEAM ROSTER — Ann", result["report"])
        self.assertNotIn("MANUALLY EDITED", result["report"])
        self.assertEqual(result["metrics"]["raids"], 2)
        shown = RosterEditor(result, self.app.last_successful_request)
        self.assertEqual(self.seats(shown), self.seats(self.author))
        # Everything a finished build shows is filled in.
        self.assertEqual(len(self.app.raid_tree.get_children()), len(result["rosters"]))
        self.assertIn("Loaded Ann's team roster", self.app.status.get())
        self.app.raid_tree.selection_set(self.app.raid_tree.get_children()[0])
        self.app.show_raid()
        self.assertIn("(team roster)", self.app.raid_title.get())
        self.app.running = False
        self.app.poll()
        self.assertTrue(self.app.edit_button.instate(["!disabled"]))
        self.assertTrue(self.app.discord_button.instate(["!disabled"]))
        self.assertTrue(all(b.instate(["!disabled"]) for b in self.app.result_buttons))
        # The editor starts from it, and a follow-up save chains to Ann's proposal.
        editor_window = VisualRosterEditorDialog(self.app)
        self.settle()
        self.assertEqual(editor_window.editor.team_parent, name)
        self.press("Save proposal", "Save proposal", "my tweak")
        editor_window.save_proposal()
        found, _ = repo.proposals(self.week)
        mine = next(p["doc"] for p in found if p["doc"]["note"] == "my tweak")
        self.assertEqual((mine["parent"], mine["author"]), (name, "Ceredwyn"))
        self.assertEqual(self.errors, [])

    def test_roster_with_open_seats_opens_in_the_editor_instead(self):
        from raid_team_ui import TeamDialog

        self.configure()
        repo = self.team.open_repo(self.team.load_settings())
        doc = self.team.build_proposal(self.author, "Ann")
        doc["roster"] = [e for e in doc["roster"] if e["player_id"] != "t0"]  # a tank missing
        doc["complete"] = False
        name = repo.add_proposal(doc)
        before = self.app.result
        dialog = TeamDialog(self.app)
        with mock.patch.object(self.app, "open_editor") as opener:
            dialog.import_selected()
        opener.assert_called_once()
        self.assertEqual(opener.call_args.kwargs["proposal"][1], name)
        self.editor_info.assert_called()  # explained why it opened in the editor
        self.assertIs(self.app.result, before)

    def test_mismatched_proposal_is_refused_before_any_window_opens(self):
        from raid_visual_editor_ui import VisualRosterEditorDialog

        doc = self.team.build_proposal(self.author, "Ann")
        doc["roster"][0]["run"] = 4
        before = len(self.root.winfo_children())
        with self.assertRaises(ValueError):
            VisualRosterEditorDialog(self.app, proposal=(doc, "x.json"))
        self.assertEqual(len(self.root.winfo_children()), before)

    def signups_only(self):
        full = self.build()
        return dict(full.original, rosters=[], signups_only=True), full.request

    def test_team_button_needs_no_schedule(self):
        self.app.result = self.app.last_successful_request = None
        self.app.poll()
        self.assertFalse(self.app.team_button.instate(["disabled"]))
        self.app.running = True
        self.app.poll()
        self.assertTrue(self.app.team_button.instate(["disabled"]))

    def test_worker_loads_signups_without_solving(self):
        import raid_gui_worker as worker

        full = self.build()
        request = dict(full.request, mode="events", events=["x"])
        sources = full.original["event_sources"]
        with (
            mock.patch.object(
                worker, "load_signup_rows", return_value=(full.rows, ["lines"], [], sources)
            ),
            mock.patch("raid_builder.solve", side_effect=AssertionError("must not solve")),
        ):
            loaded = worker.load_team_signups(request)
        self.assertTrue(loaded["signups_only"])
        self.assertEqual((loaded["rosters"], loaded["metrics"]["raids"]), ([], 0))
        self.assertEqual(loaded["event_sources"], sources)
        editor = RosterEditor(loaded, request)
        self.assertEqual(editor.layout, {})
        self.assertEqual(self.team.week_of(loaded), self.week)

    def test_load_message_stores_signups_and_calls_back(self):
        self.app.result = self.app.last_successful_request = None
        result, request = self.signups_only()
        called = []
        self.app.team_loaded = lambda: called.append(True)
        self.app.running = True
        self.app.run_id = 7
        self.app.pending_request = dict(request, operation="load_team_signups")
        self.app.messages.put((7, dict(kind="team_signups", data=result)))
        self.app.messages.put((7, dict(kind="exit", code=0)))
        self.app.poll()
        self.assertIs(self.app.team_base[0], result)
        self.assertEqual(called, [True])
        self.assertFalse(self.app.running)
        self.assertIsNone(self.app.result)

    def finish_signup_load(self, *messages):
        self.app.running = True
        self.app.run_id = 9
        for m in messages:
            self.app.messages.put((9, m))
        with mock.patch("raid_gui.messagebox.showerror"), mock.patch("raid_log.write"):
            self.app.poll()
        self.settle()

    def test_failed_or_cancelled_signup_load_never_uses_older_signups(self):
        stale = (dict(self.author.original, rosters=[], signups_only=True), self.author.request)
        bad = dict(kind="error", message="network down")
        for cancelled, messages in (
            (False, (bad, dict(kind="exit", code=1))),
            (True, (dict(kind="exit", code=-15),)),
            (False, (dict(kind="exit", code=0),)),  # ended without delivering anything
        ):
            self.app.team_base = stale
            done, failed = mock.Mock(), mock.Mock()
            with mock.patch.object(self.app, "launch_worker") as launch:
                self.app.load_team_signups(
                    snapshot=dict(signups=[], events={}), done=done, failed=failed
                )
            self.app.pending_request = launch.call_args.args[0]
            self.app.team_fresh, self.app.cancelled = False, cancelled
            self.finish_signup_load(*messages)
            done.assert_not_called()
            failed.assert_called_once_with()

    def test_main_window_keeps_updating_after_an_unexpected_error(self):
        with (
            mock.patch("raid_gui.messagebox.showerror") as shown,
            mock.patch("raid_log.write") as logged,
        ):
            for _ in range(3):
                self.app.messages.put((self.app.run_id, dict(kind="result", data={})))
                self.root.after_cancel(self.app.poll_job)
                self.app.poll_job = None
                self.app.poll()
                self.assertIsNotNone(self.app.poll_job)
        shown.assert_called_once()  # the same problem is reported once, not every 120 ms
        logged.assert_called_once()
        self.assertIn("KeyError", logged.call_args.args[1])

    def test_title_says_whether_a_team_roster_was_edited(self):
        from raid_team_ui import install_proposal

        doc = self.team.build_proposal(self.author, "Ann")
        self.assertTrue(install_proposal(self.app, doc, "a.json"))
        self.assertTrue(self.app.raid_title.get().endswith("(team roster)"))
        editor = RosterEditor(self.app.result, self.app.last_successful_request)
        self.swap_in_bench(editor)
        self.app.result = editor.result()
        self.app.render()
        self.assertTrue(self.app.raid_title.get().endswith("(team roster, edited)"))

    def test_loading_a_roster_adds_its_pugs_to_setup(self):
        from raid_team_ui import install_proposal

        doc = self.team.build_proposal(
            TeamRosterPugs.with_pug(self, "Alice", "rogue", "combat"), "Ann"
        )
        self.app.recruits.append(
            dict(
                name="Mine", role="tank", spec="feral", availability=["n1_10"], **{"class": "druid"}
            )
        )
        self.assertTrue(install_proposal(self.app, doc, "a.json"))
        self.assertEqual([r["name"] for r in self.app.recruits], ["Mine", "Alice"])
        self.assertIn("Alice", {p["name"] for p in self.app.result["players"]})

    def test_team_files_are_read_off_the_window_thread(self):
        import threading
        import time

        import raid_team_ui
        from raid_team_ui import TeamDialog

        self.configure()
        repo = self.team.open_repo(self.team.load_settings())
        name = self.team.save_proposal(repo, self.author, "Ann")
        gate, seen = threading.Event(), []
        real = self.team.open_repo

        def slow(settings):
            seen.append(threading.current_thread() is threading.main_thread())
            gate.wait(10)
            return real(settings)

        def wait_for(check):
            end = time.monotonic() + 10
            while not check() and time.monotonic() < end:
                self.root.update()
                time.sleep(0.01)
            self.assertTrue(check())

        with (
            mock.patch.object(raid_team_ui, "run_in_background", self.real_background),
            mock.patch.object(self.team, "open_repo", side_effect=slow),
        ):
            started = time.monotonic()
            dialog = TeamDialog(self.app)
            self.assertLess(time.monotonic() - started, 5)  # it did not wait for the files
            wait_for(lambda: seen)
            self.assertTrue(dialog.busy)
            self.assertTrue(dialog.final_button.instate(["disabled"]))
            dialog.refresh()  # asked again meanwhile: done once more afterwards
            self.assertTrue(dialog.again)
            gate.set()
            wait_for(lambda: not dialog.busy and dialog.docs and not dialog.again)
            self.assertEqual(seen, [False, False])
            self.assertEqual(dialog.tree.get_children(), (name,))
            self.assertFalse(dialog.final_button.instate(["disabled"]))
            # Closing the window while files are read is harmless.
            gate.clear()
            dialog.refresh()
            dialog.window.destroy()
            gate.set()
            for _ in range(20):
                self.root.update()
                time.sleep(0.01)
        self.assertEqual(self.errors, [])

    def test_unexpected_team_file_problem_is_logged_and_shown(self):
        import time

        got = []
        with mock.patch("raid_log.write") as logged:
            self.real_background(self.root, lambda: 1 / 0, lambda *a: got.append(a))
            end = time.monotonic() + 10
            while not got and time.monotonic() < end:
                self.root.update()
        self.assertIn("division by zero", got[0][1])
        logged.assert_called_once()

    def test_import_loads_the_saved_signups_without_setup_or_a_build(self):
        from raid_team_ui import TeamDialog

        self.configure()
        repo = self.team.open_repo(self.team.load_settings())
        self.swap_in_bench(self.author)
        name = self.team.save_proposal(repo, self.author, "Ann", "their roster")
        self.app.result = self.app.last_successful_request = None  # a fresh start
        dialog = TeamDialog(self.app)
        # The folder alone is enough to browse: no events entered, nothing built.
        self.assertEqual(dialog.week_var.get(), self.week)
        self.assertEqual(dialog.tree.get_children(), (name,))
        self.assertTrue(dialog.save_button.instate(["disabled"]))
        self.assertFalse(dialog.import_button.instate(["disabled"]))
        self.assertEqual(self.errors, [])
        launched = []
        with mock.patch.object(self.app, "launch_worker", side_effect=launched.append):
            dialog.import_selected()
        request = launched[0]
        self.assertEqual(request["operation"], "load_team_signups")
        self.assertEqual(request["events"], [])
        self.assertEqual(len(request["snapshot"]["rows"]), len(self.author.rows))
        self.assertEqual(
            request["snapshot"]["event_sources"],
            self.team.event_summary(self.author.original["event_sources"]),
        )
        self.assertIn("Loading the signups", dialog.status.get())
        # The worker answers; the roster is installed on those signups, like a build.
        self.app.running = True
        self.app.run_id, self.app.pending_request = 3, request
        result = dict(self.author.original, rosters=[], signups_only=True)
        self.app.messages.put((3, dict(kind="team_signups", data=result)))
        self.app.messages.put((3, dict(kind="exit", code=0)))
        self.app.poll()
        self.settle()
        self.assertFalse(dialog.window.winfo_exists())
        self.assertNotIn("snapshot", self.app.last_successful_request)
        self.assertNotIn("operation", self.app.last_successful_request)
        self.assertEqual(self.app.result["team_source"]["proposal"], name)
        shown = RosterEditor(self.app.result, self.app.last_successful_request)
        self.assertEqual(self.seats(shown), self.seats(self.author))
        self.assertEqual(len(self.app.raid_tree.get_children()), len(self.app.result["rosters"]))
        self.app.running = False
        self.app.poll()
        self.assertTrue(self.app.edit_button.instate(["!disabled"]))
        self.askyesno.assert_not_called()  # there was no schedule to replace
        self.assertEqual(self.errors, [])

    def test_same_week_loaded_here_is_used_instead_of_the_snapshot(self):
        from raid_team_ui import TeamDialog

        self.configure()
        repo = self.team.open_repo(self.team.load_settings())
        name = self.team.save_proposal(repo, self.author, "Ann")
        dialog = TeamDialog(self.app)  # setUp loaded this week's schedule
        with mock.patch.object(self.app, "launch_worker", side_effect=AssertionError("no load")):
            dialog.import_selected()
        self.assertEqual(self.app.result["team_source"]["proposal"], name)
        self.review.assert_called_once()  # it showed what would change first
        self.askyesno.assert_not_called()

    def test_week_picker_lists_weeks_in_the_folder(self):
        from raid_team_ui import TeamDialog

        self.configure()
        repo = self.team.open_repo(self.team.load_settings())
        self.team.save_proposal(repo, self.author, "Ann")
        older = self.tmp / "shared" / "weeks" / "2026-12-15" / "proposals"
        older.mkdir(parents=True)
        (self.tmp / "shared" / "weeks" / "not-a-week").mkdir()
        dialog = TeamDialog(self.app)
        self.assertEqual(tuple(dialog.week_box.cget("values")), (self.week, "2026-12-15"))
        dialog.week_var.set("2026-12-15")
        dialog.refresh()
        self.assertEqual(dialog.week, "2026-12-15")
        self.assertIn("nothing saved yet", dialog.status.get())
        self.assertEqual(dialog.tree.get_children(), ())

    def test_archive_old_raids_button_sweeps_every_finished_week(self):
        from raid_team_ui import TeamDialog

        self.configure()
        repo = self.team.open_repo(self.team.load_settings())
        for week in ("2026-01-06", "2026-01-13", "2999-01-01"):
            (self.tmp / "shared" / "weeks" / week / "proposals").mkdir(parents=True)
        self.app.team_context = lambda: None
        dialog = TeamDialog(self.app)
        self.assertEqual(str(dialog.archive_button.cget("text")), "Archive old raids")
        self.assertEqual(
            tuple(dialog.week_box.cget("values")), ("2999-01-01", "2026-01-13", "2026-01-06")
        )
        self.assertTrue(dialog.restore_button.instate(["disabled"]))
        dialog.archive_old()
        self.assertEqual(repo.archived_weeks(), {"2026-01-06", "2026-01-13"})
        self.assertEqual(tuple(dialog.week_box.cget("values")), ("2999-01-01",))
        self.assertIn("2026-01-06, 2026-01-13", self.editor_info.call_args[0][1])
        dialog.show_archived.set(True)
        dialog.refresh()
        self.assertEqual(
            tuple(dialog.week_box.cget("values")),
            ("2999-01-01", "2026-01-13  (archived)", "2026-01-06  (archived)"),
        )
        dialog.week_var.set("2026-01-06  (archived)")
        dialog.refresh()
        self.assertEqual(dialog.week, "2026-01-06")
        self.assertTrue(dialog.restore_button.instate(["!disabled"]))
        dialog.restore_week()
        self.assertEqual(repo.archived_weeks(), {"2026-01-13"})
        dialog.archive_old()  # a restored week stays restored
        self.assertEqual(repo.archived_weeks(), {"2026-01-13"})
        self.assertIn("No finished weeks", self.editor_info.call_args[0][1])

    def test_open_seats_are_shown_when_a_spot_is_left_unrostered(self):
        from raid_team_diff_ui import open_compare

        t = self.team
        author = self.build()
        full = t.build_proposal(author, "Ann")
        short = deepcopy(full)
        gone = next(r for r in short["roster"] if r["night"] == "n1" and r["role"] == "dps")
        short["roster"].remove(gone)
        d = t.diff_rosters(full, short, author.cfg)
        self.assertEqual((d["counts"]["open"], d["counts"]["newly_open"]), (1, 1))
        opens = [
            c for _, parties in d["raids"] for _, cs in parties for c in cs if c["state"] == "open"
        ]
        self.assertEqual([(c["note"], c["new"]) for c in opens], [("newly open", True)])
        self.assertEqual(d["counts"]["dropped"], 1)
        # The same vacancy in both rosters is "still open", not new.
        still = t.diff_rosters(short, short, author.cfg)
        self.assertEqual((still["counts"]["open"], still["counts"]["newly_open"]), (1, 0))
        # Filling it again removes it.
        self.assertEqual(t.diff_rosters(short, full, author.cfg)["counts"]["open"], 0)
        win = open_compare(self.root, author.cfg, {"full": full, "short": short}, "full", "short")
        self.settle()
        self.assertIn("? Open seat", win.text.get("1.0", "end"))
        self.assertIn("1 open seat(s) (1 new)", win.open_label.cget("text"))
        self.assertFalse(int(win.text.tag_cget("out", "overstrike") or 0))
        win.before_var.set("short")
        win.render()  # unchanged vacancy: hidden by Changes only, shown in the full view
        self.assertNotIn("Open seat", win.text.get("1.0", "end"))
        win.changes_only.set(False)
        win.render()
        self.assertIn("still open", win.text.get("1.0", "end"))
        win.close()

    def test_changes_window_draws_the_differences(self):
        from raid_team_diff_ui import open_compare

        a = self.build()
        before = self.team.build_proposal(a, "Ann")
        self.swap_in_bench(a)
        after = self.team.build_proposal(a, "Bob")
        sources = {"Ann's roster": before, "Bob's roster": after}
        win = open_compare(self.root, a.cfg, sources, "Ann's roster", "Bob's roster")
        self.settle()
        text = win.text.get("1.0", "end")
        self.assertIn("Barrow Deeps", text)
        self.assertIn("+ ", text)
        self.assertIn("\u2212 ", text)
        self.assertIn("hidden", text)  # unchanged seats are hidden by default
        self.assertEqual(len(win.tree.get_children()), 2)
        self.assertIn("1 new", win.chip_labels["new"].cget("text"))
        self.assertIn("1 dropped", win.chip_labels["dropped"].cget("text"))
        self.assertIn("\u2192", win.score.get())
        win.changes_only.set(False)
        win.render()
        self.assertNotIn("hidden", win.text.get("1.0", "end"))
        self.assertGreater(len(win.text.get("1.0", "end")), len(text))
        win.swap()
        self.assertEqual(win.before_var.get(), "Bob's roster")
        win.after_var.set("Bob's roster")
        win.changes_only.set(True)
        win.render()
        self.assertIn("No raid or party has changed", win.text.get("1.0", "end"))
        self.assertEqual(win.tree.get_children(), ())
        win.close()

    def test_review_window_returns_the_officers_choice(self):
        a = self.build()
        before = self.team.build_proposal(a, "Ann")
        self.swap_in_bench(a)
        after = self.team.build_proposal(a, "Bob")
        import raid_team_diff_ui

        for label, expected in (("Load as schedule", True), ("Cancel", False)):

            def press(label=label):
                import tkinter as tk
                from tkinter import ttk

                top = next(
                    w
                    for w in self.root.winfo_children()
                    if isinstance(w, tk.Toplevel)
                    and w.title() == "Changes from your current schedule"
                )
                button = next(
                    w
                    for w in self._walk(top)
                    if isinstance(w, ttk.Button) and w.cget("text") == label
                )
                try:
                    button.invoke()
                except Exception:
                    top.destroy()
                    raise

            self.root.after(300, press)
            self.assertEqual(
                raid_team_diff_ui.review_changes(
                    self.root, a.cfg, before, after, "Current", "Bob's", "Load as schedule"
                ),
                expected,
            )

    def test_compare_rosters_picks_sensible_defaults(self):
        from raid_team_ui import TeamDialog

        self.configure()
        repo = self.team.open_repo(self.team.load_settings())
        first = self.team.save_proposal(repo, self.author, "Ann", "first")
        self.swap_in_bench(self.author)
        second = self.team.save_proposal(repo, self.author, "Bob", "second")
        repo.set_final(self.week, first, "Ceredwyn")
        dialog = TeamDialog(self.app)
        dialog.tree.selection_set(second)
        with mock.patch("raid_team_ui.open_compare") as opened:
            dialog.compare()
        sources, before, after = opened.call_args.args[2:5]
        self.assertTrue(before.startswith("FINAL"))  # compared against the final
        self.assertIn("Bob", after)
        self.assertIn("Your current schedule", sources)
        self.assertEqual(len(sources), 3)
        self.assertTrue(dialog.compare_button.instate(["!disabled"]))

    def test_compare_needs_two_rosters(self):
        from raid_team_ui import TeamDialog

        self.configure()
        self.app.team_context = lambda: None
        dialog = TeamDialog(self.app)
        self.assertTrue(dialog.compare_button.instate(["disabled"]))
        dialog.compare()
        self.editor_info.assert_called()  # same tkinter module as the team patch
        self.assertTrue(dialog.last_button.instate(["disabled"]))

    def test_current_week_is_never_swept(self):
        self.configure()
        repo = self.team.open_repo(self.team.load_settings())
        (self.tmp / "shared" / "weeks" / "2999-01-01" / "proposals").mkdir(parents=True)
        self.assertEqual(repo.archive_old("Ceredwyn"), [])
        with self.assertRaisesRegex(self.team.TeamError, "not over until 2999-01-07"):
            repo.set_archived("2999-01-01", True, "Ceredwyn")

    def test_archive_rules_and_log(self):
        from datetime import date, datetime, timezone

        t = self.team
        tuesday = "2026-12-15"  # lockout ends Monday 2026-12-21
        self.assertEqual(t.week_end(tuesday), date(2026, 12, 21))
        self.assertFalse(t.can_archive(tuesday, date(2026, 12, 21)))
        self.assertTrue(t.can_archive(tuesday, date(2026, 12, 22)))
        self.assertFalse(t.can_archive("2026-12-16", date(2030, 1, 1)))  # not a Tuesday
        (self.tmp / "shared").mkdir()
        repo = t.TeamRepo(t.FolderStore(self.tmp / "shared"))
        today = date(2026, 12, 23)
        with self.assertRaises(t.TeamError):
            repo.set_archived(tuesday, True, "  ", today=today)
        at = lambda sec: datetime(2026, 12, 23, 12, 0, sec, tzinfo=timezone.utc)  # noqa: E731
        repo.set_archived(tuesday, True, "Ann", now=at(1), today=today)
        repo.set_archived(tuesday, False, "Bob", now=at(2))
        repo.set_archived(tuesday, True, "Cy", now=at(3), today=today)
        repo.set_archived("2026-12-08", True, "Cy", now=at(4), today=today)
        repo.set_archived("2026-12-08", False, "Cy", now=at(5))
        self.assertEqual(repo.archived_weeks(), {tuesday})  # newest record wins per week
        folder = self.tmp / "shared" / "archive"
        (folder / "garbage.json").write_text("{}")
        (folder / "2026-12-16_2026-12-23T120009.000000Z_archive_x.json").write_text("{}")
        self.assertEqual(repo.archived_weeks(), {tuesday})  # junk and non-Tuesday names ignored
        # Never overwritten: same instant and author gets a numbered copy.
        first = repo.set_archived(tuesday, True, "Ann", now=at(6), today=today)
        second = repo.set_archived(tuesday, True, "Ann", now=at(6), today=today)
        self.assertNotEqual(first, second)
        self.assertEqual(repo.archived_weeks(), {tuesday})

    def test_week_file_must_be_usable(self):
        self.configure()
        repo = self.team.open_repo(self.team.load_settings())
        self.team.save_proposal(repo, self.author, "Ann")
        info = repo.week_info(self.week)
        self.assertEqual(len(info["signups"]), len(self.author.rows))
        path = self.tmp / "shared" / "weeks" / self.week / "week.json"
        path.write_text(json.dumps(dict(info, signups="nope")))
        with self.assertRaises(self.team.TeamError):
            repo.week_info(self.week)
        path.unlink()
        with self.assertRaises(self.team.TeamError):
            repo.week_info(self.week)

    def test_worker_builds_signups_from_a_snapshot_without_fetching(self):
        import raid_gui_worker as worker

        full = self.build()
        request = dict(
            full.request,
            events=[],
            snapshot=dict(rows=full.rows, event_sources=full.original["event_sources"]),
        )
        with (
            mock.patch("raid_helper.load_event", side_effect=AssertionError("no fetch")),
            mock.patch("raid_builder.solve", side_effect=AssertionError("must not solve")),
        ):
            loaded = worker.load_team_signups(request)
        self.assertEqual(self.team.week_of(loaded), self.week)
        self.assertEqual(RosterEditor(loaded, request).layout, {})

    def team_proposal(self, repo, name):
        return repo.load_proposal(self.week, name), name

    def test_refresh_button_follows_setup_and_run_state(self):
        self.app.event_text.delete("1.0", "end")
        self.app.running = False
        self.app.poll()
        self.assertTrue(self.app.refresh_signups_button.instate(["disabled"]))
        self.app.event_text.insert("1.0", "123456")
        self.app.poll()
        self.assertFalse(self.app.refresh_signups_button.instate(["disabled"]))
        self.app.running = True
        self.app.poll()
        self.assertTrue(self.app.refresh_signups_button.instate(["disabled"]))
        self.app.running = False

    def refresh_with(self, fresh_editor):
        """Run the second half of Refresh signups against already-loaded signups."""
        from raid_team_ui import finish_refresh

        fresh = dict(fresh_editor.original, rosters=[], signups_only=True)
        self.app.team_base = (fresh, fresh_editor.request)
        finish_refresh(self.app)

    def test_refresh_without_a_schedule_just_loads_signups(self):
        self.app.result = self.app.last_successful_request = None
        self.refresh_with(self.build())
        self.assertIsNone(self.app.result)
        self.assertIn("No schedule is loaded", self.app.status.get())

    def test_refresh_with_unchanged_signups_leaves_the_schedule_alone(self):
        before = self.app.result
        self.refresh_with(self.build())
        self.assertIs(self.app.result, before)
        self.assertIn("unchanged", self.app.status.get())
        self.askyesno.assert_not_called()

    def test_refresh_with_a_bench_change_keeps_the_roster(self):
        before = self.app.result
        self.refresh_with(self.build_without("x"))
        self.assertIsNot(self.app.result, before)
        self.assertIn("Signups refreshed. 20 of 20 seats kept.", self.app.status.get())
        self.assertIn("SIGNUPS REFRESHED", self.app.result["report"])
        self.assertTrue(self.app.result["refreshed_at"])
        shown = RosterEditor(self.app.result, self.app.last_successful_request)
        self.assertEqual(self.seats(shown), self.seats(self.author))
        self.askyesno.assert_not_called()
        self.app.raid_tree.selection_set(self.app.raid_tree.get_children()[0])
        self.app.show_raid()
        self.assertIn("(signups refreshed)", self.app.raid_title.get())

    def build_without(self, pid):
        editor = self.build()
        rows = [r for r in editor.rows if r["player"] != pid]
        fresh = dict(editor.original, planning_rows=rows, rosters=[], signups_only=True)
        return RosterEditor(fresh, editor.request)

    def test_refresh_when_a_seated_player_withdrew_asks_then_opens_the_editor(self):
        before = self.app.result
        fresh = self.build_without("t3")  # a seated healer left the signups
        with mock.patch.object(self.app, "open_editor") as opener:
            self.refresh_with(fresh)
            self.askyesno.assert_called_once()
            self.assertIn("Pt3", self.askyesno.call_args.args[1])
            opener.assert_called_once()
        self.assertIs(self.app.result, before)  # nothing installed while seats are open

    def test_refresh_declined_changes_nothing(self):
        before = self.app.result
        self.askyesno.return_value = False
        with mock.patch.object(self.app, "open_editor") as opener:
            self.refresh_with(self.build_without("t3"))
            opener.assert_not_called()
        self.assertIs(self.app.result, before)

    def test_refresh_for_a_different_week_is_refused(self):
        before = self.app.result
        fresh = self.build_without("x")
        fresh.original["event_sources"] = {
            "n1_10": dict(event_id="9", date="2027-01-05"),
        }
        self.refresh_with(fresh)
        self.assertIs(self.app.result, before)
        self.editor_info.assert_called()

    def test_refresh_keeps_the_team_roster_label_and_parent(self):
        from raid_team_ui import install_proposal

        self.configure()
        repo = self.team.open_repo(self.team.load_settings())
        name = self.team.save_proposal(repo, self.author, "Ann", "base")
        install_proposal(self.app, repo.load_proposal(self.week, name), name)
        self.refresh_with(self.build_without("x"))
        self.assertEqual(self.app.result["team_source"]["proposal"], name)
        self.assertTrue(self.app.result["refreshed_at"])


def fake_draft(title, night, channel, event="111111111111111111"):
    return {
        "night": night,
        "title": title,
        "raid_count": 1,
        "group_count": 2,
        "player_count": 10,
        "source_event": {"event_id": event, "channel_id": channel},
        "groups": [],
        "warnings": [],
    }


class GuildRosterImport(unittest.TestCase):
    """Reading a guild's characters from WCL, level 60 only, for the profile import review."""

    CLASS_NAMES = {2: "druid", 4: "mage", 11: "warrior"}

    @staticmethod
    def character(ident, name, class_id=4, level=60):
        row = dict(id=ident, name=name, classID=class_id)
        if level is not None:
            row["level"] = level
        return row

    def client(self, pages, guild=None, level_field=True, errors=None):
        import json as jsonlib

        from raid_wcl import WCLClient

        calls = self.calls = []
        guild = {"id": 777, "name": "Forever Guild"} if guild is None else guild

        def request(url, payload, headers):
            if "oauth/token" in url:
                return {"access_token": "t"}
            body = jsonlib.loads(payload)
            calls.append(body)
            query = body["query"]
            if errors and errors(body):
                return {"errors": [{"message": errors(body)}]}
            if "GuildLookup" in query:
                return {"data": {"guildData": {"guild": guild}}}
            if "level" in query and not level_field:
                return {"errors": [{"message": 'Cannot query field "level" on type "Character".'}]}
            page = body["variables"]["page"]
            rows = pages[page - 1]
            return {
                "data": {
                    "characterData": {
                        "characters": {"data": rows, "has_more_pages": page < len(pages)}
                    }
                }
            }

        return WCLClient("id", "secret", request, cache=None)

    def test_guild_reference_accepts_ids_and_wcl_guild_pages(self):
        from raid_wcl import guild_reference

        self.assertEqual(guild_reference(" 12345 "), {"id": 12345})
        for url in (
            "https://forever.warcraftlogs.com/guild/id/12345",
            "https://www.warcraftlogs.com/guild/characters/12345",
            "https://forever.warcraftlogs.com/guild/reports/12345/",
        ):
            self.assertEqual(guild_reference(url), {"id": 12345}, url)
        self.assertEqual(
            guild_reference("https://forever.warcraftlogs.com/guild/us/some-realm/The%20Guild"),
            {"serverRegion": "US", "serverSlug": "some-realm", "name": "The Guild"},
        )
        for bad in (
            "",
            "0",
            "guild",
            "http://forever.warcraftlogs.com/guild/id/1",
            "https://evil.example/guild/id/1",
            "https://forever.warcraftlogs.com/reports/AbCdEfGh12345678",
            "https://forever.warcraftlogs.com/guild/id/abc",
        ):
            with self.assertRaises(ValueError, msg=bad):
                guild_reference(bad)

    def test_keeps_only_level_60_across_pages_and_dedupes(self):
        client = self.client(
            [
                [
                    self.character(1, "Ann", 4, 60),
                    self.character(2, "Low", 4, 42),
                    self.character(3, "Bob", 11, 60),
                ],
                [self.character(1, "Ann", 4, 60), self.character(4, "Cy", 2, 60)],
            ]
        )
        client.authenticate()
        result = client.guild_roster("https://forever.warcraftlogs.com/guild/id/777")
        self.assertEqual([c["name"] for c in result["characters"]], ["Ann", "Bob", "Cy"])
        self.assertEqual({c["class"] for c in result["characters"]}, {"mage", "warrior", "druid"})
        self.assertEqual(
            (result["title"], result["code"], result["kind"]),
            ("Forever Guild", "guild-777", "guild"),
        )
        self.assertTrue(result["level_filtered"])
        self.assertEqual(result["skipped"]["level"], 1)
        self.assertFalse(result["truncated"])
        self.assertIn("level 60", result["zone"])
        from raid_wcl_ui import report_summary

        self.assertIn("1 below level 60 left out", report_summary(result))

    def test_unknown_class_and_missing_level_are_handled(self):
        client = self.client(
            [
                [
                    self.character(1, "NoLevel", 4, None),
                    self.character(2, "DeathKnight", 99, 60),
                    self.character(3, "Ok", 2, 60),
                ]
            ]
        )
        client.authenticate()
        result = client.guild_roster("777")
        self.assertEqual([c["name"] for c in result["characters"]], ["NoLevel", "Ok"])
        self.assertEqual(result["skipped"]["class_"], 1)
        self.assertEqual(result["skipped"]["unknown_level"], 1)
        from raid_wcl_ui import report_summary

        self.assertIn("1 with no level shown included", report_summary(result))

    def test_falls_back_when_wcl_has_no_level_field(self):
        client = self.client(
            [[self.character(1, "Ann", 4, None), self.character(2, "Low", 4, 12)]],
            level_field=False,
        )
        client.authenticate()
        result = client.guild_roster("777")
        self.assertEqual(sorted(c["name"] for c in result["characters"]), ["Ann", "Low"])
        self.assertFalse(result["level_filtered"])
        self.assertIn("no level", result["zone"])
        self.assertTrue(
            any("level" not in c["query"] for c in self.calls if "GuildRoster" in c["query"])
        )
        from raid_wcl_ui import report_summary

        self.assertIn("no level data", report_summary(result))

    def test_name_lookup_sends_server_and_region(self):
        client = self.client([[self.character(1, "Ann")]])
        client.authenticate()
        client.guild_roster("https://forever.warcraftlogs.com/guild/eu/some-realm/The+Guild")
        lookup = next(c for c in self.calls if "GuildLookup" in c["query"])
        self.assertEqual(
            lookup["variables"],
            {"serverRegion": "EU", "serverSlug": "some-realm", "name": "The Guild"},
        )

    def test_errors_are_reported_plainly(self):
        from raid_wcl import WCLError, WCLQuotaError

        client = self.client([[self.character(1, "Ann")]], guild={"id": None, "name": None})
        client.authenticate()
        with self.assertRaisesRegex(WCLError, "Guild not found"):
            client.guild_roster("777")
        client = self.client([[]], errors=lambda b: "boom" if "GuildRoster" in b["query"] else "")
        client.authenticate()
        with self.assertRaisesRegex(WCLError, "WCL guild lookup failed: boom"):
            client.guild_roster("777")
        client = self.client(
            [[]],
            errors=lambda b: (
                "You have exceeded your points limit" if "GuildRoster" in b["query"] else ""
            ),
        )
        client.authenticate()
        with self.assertRaises(WCLQuotaError):
            client.guild_roster("777")
        client = self.client([[self.character(1, "Low", 4, 20)]])
        client.authenticate()
        with self.assertRaisesRegex(WCLError, "No level 60 characters"):
            client.guild_roster("777")

    def test_long_roster_is_cut_at_the_page_limit_and_can_be_cancelled(self):
        from raid_wcl import MAX_ROSTER_PAGES, WCLError

        pages = [[self.character(100 + i, f"P{i}")] for i in range(MAX_ROSTER_PAGES + 3)]
        client = self.client(pages)
        client.authenticate()
        result = client.guild_roster("777")
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["characters"]), MAX_ROSTER_PAGES)
        from raid_wcl_ui import report_summary

        self.assertIn("first 1,000", report_summary(result))
        client = self.client(pages)
        client.authenticate()
        with self.assertRaisesRegex(WCLError, "cancelled"):
            client.guild_roster("777", cancelled=lambda: True)

    def test_guild_import_is_source_only(self):
        import importlib

        import raid_wcl_ui

        self.assertTrue(raid_wcl_ui.SHOW_GUILD_IMPORT)
        with mock.patch("raid_paths.FROZEN", True):
            importlib.reload(raid_wcl_ui)
            self.assertFalse(raid_wcl_ui.SHOW_GUILD_IMPORT)
        importlib.reload(raid_wcl_ui)
        self.assertTrue(raid_wcl_ui.SHOW_GUILD_IMPORT)

    def dialog_stub(self):
        from raid_wcl_ui import WCLDialog

        d = WCLDialog.__new__(WCLDialog)
        d.running = False
        d.buttons = []
        d.close_btn = mock.Mock()
        d.progress = mock.Mock()
        d.body = mock.Mock()
        d.status = mock.Mock()
        d.window = mock.Mock()
        d.store = mock.Mock()
        d.client_id = mock.Mock()
        d.secret = mock.Mock()
        d.targets = []
        d.profile_import_enabled = True
        return d

    def test_guild_import_opens_the_same_review_without_saving(self):
        d = self.dialog_stub()
        report = dict(kind="guild", characters=[dict(id=1, name="Ann", **{"class": "mage"})])
        report.update(
            skipped=dict(level=2, class_=0, unknown_level=0), level_filtered=True, truncated=False
        )
        with (
            mock.patch(
                "raid_wcl_ui.simpledialog.askstring",
                return_value="https://forever.warcraftlogs.com/guild/id/777",
            ),
            mock.patch("raid_wcl_ui.WCLClient") as client,
            mock.patch("raid_wcl_ui.threading.Thread") as thread,
            mock.patch("raid_wcl_ui.ReportImportDialog") as review,
        ):
            client.return_value.guild_roster.return_value = report
            thread.side_effect = lambda **kw: mock.Mock(start=kw["target"])
            d.import_guild()
            d.poll_report()
            review.assert_called_once_with(d, report)
            self.assertEqual(
                client.return_value.guild_roster.call_args.args[0],
                "https://forever.warcraftlogs.com/guild/id/777",
            )
        self.assertFalse(d.running)
        d.store.link_wcl_batch.assert_not_called()

    def test_guild_import_rejects_bad_input_and_needs_signups_or_profile_mode(self):
        d = self.dialog_stub()
        with (
            mock.patch("raid_wcl_ui.simpledialog.askstring", return_value="not a guild"),
            mock.patch("raid_wcl_ui.messagebox.showerror") as error,
            mock.patch("raid_wcl_ui.WCLClient") as client,
        ):
            d.import_guild()
            error.assert_called_once()
            client.assert_not_called()
        d.profile_import_enabled = False
        with (
            mock.patch("raid_wcl_ui.messagebox.showinfo") as info,
            mock.patch("raid_wcl_ui.simpledialog.askstring") as ask,
        ):
            d.import_guild()
            info.assert_called_once()
            ask.assert_not_called()


class PublishAllRaids(unittest.TestCase):
    """The Raid-Helper publishing menu: All raids is the default and uses each raid's channel."""

    def setUp(self):
        import tkinter as tk

        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"No graphical display: {e}")
        self.addCleanup(self.root.destroy)
        self.fakes = [
            fake_draft("Barrow Deeps", "Tuesday", "100000000000000001"),
            fake_draft("Hyjal Summit", "Tuesday", "100000000000000002"),
            fake_draft("Barrow Deeps", "Sunday", "100000000000000003"),
        ]
        patch = mock.patch("raid_helper_draft_ui.drafts", return_value=self.fakes)
        patch.start()
        self.addCleanup(patch.stop)
        self.window_patches = [
            mock.patch("raid_helper_draft_ui.messagebox.showinfo"),
            mock.patch("raid_helper_draft_ui.messagebox.showwarning"),
            mock.patch("raid_helper_draft_ui.messagebox.showerror"),
        ]
        self.info, self.warning, self.error = (p.start() for p in self.window_patches)
        for p in self.window_patches:
            self.addCleanup(p.stop)

    def dialog(self):
        from raid_helper_draft_ui import RaidHelperDraftDialog

        dialog = RaidHelperDraftDialog(self.root, {})
        self.addCleanup(lambda: dialog.window.winfo_exists() and dialog.window.destroy())
        self.root.update()
        return dialog

    def test_all_raids_is_the_default_first_choice(self):
        dialog = self.dialog()
        values = list(dialog.combo.cget("values"))
        self.assertEqual(len(values), 4)
        self.assertTrue(values[0].startswith("All raids"))
        self.assertEqual(dialog.combo.current(), 0)
        self.assertEqual(dialog.selected(), self.fakes)
        self.assertEqual(str(dialog.channel_entry.cget("state")), "disabled")
        self.assertIn("own signup channel", dialog.channel.get())
        preview = dialog.preview.get("1.0", "end")
        for fake in self.fakes:
            self.assertIn(f"Destination channel: {fake['source_event']['channel_id']}", preview)
        dialog.combo.current(2)
        dialog.select()
        self.assertEqual(dialog.selected(), [self.fakes[1]])
        self.assertEqual(dialog.channel.get(), "100000000000000002")
        self.assertEqual(str(dialog.channel_entry.cget("state")), "normal")
        dialog.combo.current(0)
        dialog.select()
        self.assertEqual(str(dialog.channel_entry.cget("state")), "disabled")

    def test_all_raids_sends_each_roster_to_its_own_channel(self):
        dialog = self.dialog()
        dialog.publisher = mock.Mock()
        dialog.key.set("x" * 40)
        with (
            mock.patch("raid_helper_draft_ui.credential", return_value="KEY"),
            mock.patch("raid_helper_draft_ui.messagebox.askyesno", return_value=True) as ask,
            mock.patch.object(dialog, "launch", side_effect=lambda action, work: work()) as launch,
        ):
            dialog._publish_native()
        sent = [
            (c.args[0]["night"], c.args[1], c.args[2])
            for c in dialog.publisher.publish.call_args_list
        ]
        self.assertEqual(
            sent,
            [
                ("Tuesday", "100000000000000001", "KEY"),
                ("Tuesday", "100000000000000002", "KEY"),
                ("Sunday", "100000000000000003", "KEY"),
            ],
        )
        launch.assert_called_once()
        asked = ask.call_args.args[1]
        for fake in self.fakes:
            self.assertIn(fake["source_event"]["channel_id"], asked)

    def test_single_raid_still_uses_the_channel_box(self):
        dialog = self.dialog()
        dialog.publisher = mock.Mock()
        dialog.combo.current(1)
        dialog.select()
        dialog.channel.set("999999999999999999")
        with (
            mock.patch("raid_helper_draft_ui.credential", return_value="KEY"),
            mock.patch("raid_helper_draft_ui.messagebox.askyesno", return_value=True),
            mock.patch.object(dialog, "launch", side_effect=lambda action, work: work()),
        ):
            dialog._publish_native()
        dialog.publisher.publish.assert_called_once_with(self.fakes[0], "999999999999999999", "KEY")

    def test_known_channels_are_shown_by_name_and_sent_by_id(self):
        from raid_helper_draft import channel_label, preview_text

        self.fakes[0]["source_event"]["channel_name"] = "tues-barrow"
        self.fakes[1]["source_event"]["channel_name"] = "tues-20s"
        dialog = self.dialog()
        preview = dialog.preview.get("1.0", "end")
        self.assertIn("Destination channel: #tues-barrow", preview)
        self.assertIn("Source channel: #tues-20s", preview)
        self.assertNotIn("100000000000000001", preview)
        self.assertIn("Destination channel: 100000000000000003", preview)  # name unknown
        self.assertIn("Source channel: Not available", preview_text(fake_draft("X", "Y", "")))
        self.assertEqual(channel_label({"channel_id": "", "channel_name": "x"}), "")

        dialog.publisher = mock.Mock()
        dialog.combo.current(1)
        dialog.select()
        self.assertEqual(dialog.channel.get(), "#tues-barrow")
        with (
            mock.patch("raid_helper_draft_ui.credential", return_value="KEY"),
            mock.patch("raid_helper_draft_ui.messagebox.askyesno", return_value=True) as ask,
            mock.patch.object(dialog, "launch", side_effect=lambda action, work: work()),
        ):
            for typed, sent in (
                ("#tues-barrow", "100000000000000001"),
                ("Tues-20s", "100000000000000002"),
                ("999999999999999999", "999999999999999999"),
            ):
                dialog.channel.set(typed)
                dialog._publish_native()
                self.assertEqual(dialog.publisher.publish.call_args.args[1], sent)
                self.assertIn(typed, ask.call_args.args[1])
            dialog.publisher.publish.reset_mock()
            for unknown in ("#general", "", "123"):
                dialog.channel.set(unknown)
                dialog._publish_native()
            dialog.publisher.publish.assert_not_called()
            self.assertEqual(self.error.call_count, 3)

    def test_import_keeps_the_channel_name(self):
        sources = {}
        event = dict(
            id="1",
            title="Hyjal 20 Man",
            date="22-12-2026",
            channelId="100000000000000001",
            channelName="dec-22-tues-20s",
            signUps=[],
        )
        rh.events_to_rows([event], config(), event_sources=sources)
        self.assertEqual(sources["n1_20"]["channel_name"], "dec-22-tues-20s")

    def test_a_raid_without_a_channel_blocks_the_whole_send(self):
        self.fakes[1]["source_event"]["channel_id"] = ""
        dialog = self.dialog()
        dialog.publisher = mock.Mock()
        with (
            mock.patch("raid_helper_draft_ui.credential", return_value="KEY"),
            mock.patch("raid_helper_draft_ui.messagebox.askyesno", return_value=True),
        ):
            dialog._publish_native()
        self.error.assert_called()
        self.assertIn("Hyjal Summit", self.error.call_args.args[1])
        dialog.publisher.publish.assert_not_called()

    def test_one_failed_raid_does_not_stop_the_others(self):
        from raid_helper_draft_ui import publish_drafts
        from raid_helper_publish import PublishError

        publisher = mock.Mock()
        publisher.publish.side_effect = [None, PublishError("channel is private"), None]
        outcomes = publish_drafts(publisher, self.fakes, None, "KEY")
        self.assertEqual([e for _, e in outcomes], [None, "channel is private", None])
        self.assertEqual(publisher.publish.call_count, 3)

    def test_one_raid_tools_ask_for_a_single_raid_under_all_raids(self):
        dialog = self.dialog()
        dialog.check()
        dialog.open_comp()
        self.assertEqual(self.info.call_count, 2)
        self.assertEqual(dialog.publisher.__class__.__name__, "Publisher")


class ErrorLog(unittest.TestCase):
    def test_log_appends_rolls_over_and_never_raises(self):
        import raid_log

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data" / "error_log.txt"
            with mock.patch.object(raid_log, "LOG_PATH", path):
                try:
                    raise RuntimeError("first")
                except RuntimeError:
                    raid_log.write("Here")
                raid_log.write("There", "second")
                text = path.read_text()
                self.assertIn("RuntimeError: first", text)
                self.assertIn("There\nsecond", text)
                with mock.patch.object(raid_log, "MAX_LOG_BYTES", 10):
                    raid_log.write("New file", "third")
                self.assertNotIn("second", path.read_text())
                self.assertIn("second", path.with_name("error_log_old.txt").read_text())
            with mock.patch.object(raid_log, "LOG_PATH", Path(tmp)):  # a folder: cannot write
                raid_log.write("Nowhere", "x")


class PackagedBuildSupport(unittest.TestCase):
    """Behaviour a PyInstaller .exe depends on, exercised without building one."""

    def test_bundled_config_is_used_unless_a_copy_sits_next_to_the_exe(self):
        import raid_paths

        with tempfile.TemporaryDirectory() as tmp:
            exe_dir, bundle = Path(tmp) / "exe", Path(tmp) / "bundle"
            (bundle / "config").mkdir(parents=True)
            (bundle / "config" / "config.json").write_text("{}")
            exe_dir.mkdir()
            with (
                mock.patch.object(raid_paths, "FROZEN", True),
                mock.patch.object(raid_paths, "ROOT", exe_dir),
                mock.patch.object(raid_paths, "CONFIG_DIR", bundle / "config"),
            ):
                self.assertEqual(
                    raid_paths.config_file("config.json"), bundle / "config" / "config.json"
                )
                self.assertEqual(
                    raid_paths.config_file("config.json", exe_dir),
                    bundle / "config" / "config.json",
                )
                (exe_dir / "config").mkdir()
                (exe_dir / "config" / "config.json").write_text("{}")
                self.assertEqual(
                    raid_paths.config_file("config.json"), exe_dir / "config" / "config.json"
                )
            # Not packaged: unchanged behaviour (a missing file still names the config folder).
            self.assertEqual(
                raid_paths.config_file("nope.json", exe_dir), exe_dir / "config" / "nope.json"
            )

    def test_worker_is_relaunched_through_the_exe_when_packaged(self):
        import raid_gui

        self.assertEqual(
            raid_gui.worker_command("C:/x/Raid_Builder.exe", "r.json", frozen=True),
            ["C:/x/Raid_Builder.exe", "--worker", "r.json"],
        )
        normal = raid_gui.worker_command("python", "r.json", frozen=False)
        self.assertEqual((normal[0], normal[1]), ("python", "-u"))
        self.assertTrue(normal[2].endswith("raid_gui_worker.py"))
        with (
            mock.patch.object(sys, "argv", ["Raid_Builder.exe", "--worker", "r.json"]),
            mock.patch("raid_gui_worker.main", return_value=0) as worker,
            self.assertRaises(SystemExit) as stopped,
        ):
            raid_gui.main()
        self.assertEqual(stopped.exception.code, 0)
        worker.assert_called_once()

    def test_windowed_worker_gets_a_stdout(self):
        import io
        import os

        import raid_gui_worker as worker

        read, write = os.pipe()
        self.addCleanup(os.close, read)
        real = io.FileIO
        opened = real(write, "w", closefd=True)
        self.addCleanup(opened.close)
        with (
            mock.patch.object(sys, "stdout", None),
            mock.patch.object(sys, "stderr", None),
            mock.patch.object(worker.io, "FileIO", return_value=opened),
        ):
            worker.ensure_stdio()
            self.assertIsNotNone(sys.stdout)
            self.assertIs(sys.stderr, sys.stdout)
            worker.emit("status", message="hello")
            sys.stdout.close()
        self.assertIn(b'"hello"', os.read(read, 200))
        with (
            mock.patch.object(sys, "stdout", None),
            mock.patch.object(sys, "stderr", None),
            mock.patch.object(worker.io, "FileIO", side_effect=OSError),
        ):
            worker.ensure_stdio()  # no usable handle: output is discarded, not a crash
            worker.emit("status", message="dropped")
            self.assertIsNotNone(sys.stdout)
            sys.stdout.close()

    def test_selftest_checks_the_bundled_pieces(self):
        import raid_gui_worker as worker

        report = worker.selftest()
        self.assertTrue(report["solved"])
        self.assertEqual(report["raids"], ["10", "20", "40"])

    def test_packaged_build_can_remember_wcl_credentials_from_its_bundle(self):
        import raid_wcl

        with tempfile.TemporaryDirectory() as tmp:
            root, bundle_dev = Path(tmp) / "exe", Path(tmp) / "bundle-dev"
            root.mkdir()
            bundle_dev.mkdir()
            with (
                mock.patch.object(raid_wcl, "APP_ROOT", root),
                mock.patch.object(raid_wcl, "DEV_DIR", bundle_dev),
            ):
                self.assertFalse(raid_wcl.local_credentials_enabled(root))
                (bundle_dev / raid_wcl.CREDENTIALS_TEST_MARKER).write_text("")
                self.assertTrue(raid_wcl.local_credentials_enabled(root))
                self.assertFalse(raid_wcl.local_credentials_enabled(Path(tmp) / "elsewhere"))


class WindowPlacement(unittest.TestCase):
    def test_maximize_fills_the_work_area_not_the_taskbar(self):
        import tkinter as tk

        from raid_gui_layout import fill_work_area

        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(str(e))
        self.addCleanup(root.destroy)
        win = tk.Toplevel(root)
        win.geometry("300x200+50+50")
        root.update()
        # A taskbar along the bottom of a 1920x1080 monitor leaves 1920x1040 usable.
        with mock.patch("raid_gui_layout.monitor_work_area", return_value=(0, 0, 1920, 1040)):
            self.assertTrue(fill_work_area(win))
        root.update()
        border = max(0, win.winfo_rootx() - win.winfo_x())
        title = max(0, win.winfo_rooty() - win.winfo_y())
        self.assertEqual(win.winfo_width(), 1920 - 2 * border)
        self.assertEqual(win.winfo_height(), 1040 - title - border)
        with mock.patch("raid_gui_layout.monitor_work_area", return_value=None):
            self.assertFalse(fill_work_area(win))  # not Windows: caller maximizes normally

    def test_centres_over_the_owner_on_its_own_monitor(self):
        from raid_gui_layout import place_window

        second = (1920, 0, 1920, 1040)  # a monitor to the right of the main one
        owner = (2300, 200, 1000, 700)
        self.assertEqual(place_window((600, 400), second, owner), (2500, 350))

    def test_stays_inside_the_monitor(self):
        from raid_gui_layout import place_window

        second = (1920, 0, 1920, 1040)
        # Owner dragged half off the left edge of the second monitor.
        self.assertEqual(place_window((600, 400), second, (1500, 900, 800, 600))[0], 1920)
        # Owner near the bottom-right corner.
        x, y = place_window((600, 400), second, (3500, 1000, 400, 400))
        self.assertEqual((x + 600, y + 400), (3840, 1040))
        # A monitor to the left of the main one has negative coordinates.
        left = (-1280, 0, 1280, 1024)
        self.assertEqual(place_window((600, 400), left, (-1100, 100, 800, 600)), (-1100 + 100, 200))

    def test_without_an_owner_it_centres_on_the_monitor(self):
        from raid_gui_layout import place_window

        self.assertEqual(place_window((800, 600), (1920, 0, 1920, 1080)), (2480, 240))

    def test_window_larger_than_monitor_is_pinned_to_its_corner(self):
        from raid_gui_layout import place_window

        self.assertEqual(
            place_window((3000, 2000), (100, 50, 1000, 800), (0, 0, 10, 10)), (100, 50)
        )

    def test_fit_window_opens_on_the_owners_monitor(self):
        try:
            import tkinter as tk
        except ImportError as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"No graphical display: {e}")
        from raid_gui_layout import fit_window, place_window

        try:
            root.geometry("600x400+100+80")
            root.update()
            top = tk.Toplevel(root)
            monitor = (1000, 0, 1200, 900)
            with mock.patch("raid_gui_layout.monitor_work_area", return_value=monitor):
                fit_window(top, (500, 300), (300, 200))
            top.update_idletasks()
            size, x, y = top.geometry().split("+")[0], *map(int, top.geometry().split("+")[1:])
            self.assertEqual(size, "500x300")
            # Wanted: centred over the owner but never outside the chosen monitor.
            owner_bounds = (
                root.winfo_rootx(),
                root.winfo_rooty(),
                root.winfo_width(),
                root.winfo_height(),
            )
            self.assertEqual((x, y), place_window((500, 300), monitor, owner_bounds))
            # The monitor's size, not the main screen's, limits the window.
            with mock.patch("raid_gui_layout.monitor_work_area", return_value=(0, 0, 400, 300)):
                small = tk.Toplevel(root)
                fit_window(small, (900, 700), (200, 150))
            small.update_idletasks()
            self.assertEqual(small.geometry().split("+")[0], "340x200")
        finally:
            root.destroy()


class FindRaids(unittest.TestCase):
    """Raid-Helper's server list turned into the week's signup sources."""

    WEEK = date(2026, 12, 22)
    SERVER = "100000000000000009"

    def event(self, i, title, day, **more):
        start = datetime(2026, 12, day, 2, tzinfo=timezone.utc)  # 9 pm the day before
        return dict(id=str(10**17 + i), title=title, startTime=int(start.timestamp()), **more)

    def server(self):
        """(fetch, load, log) of a pretend server with two pages of events."""
        pages = [
            [
                self.event(1, "Hyjal Tuesday/Wednesday 20 Man", 23, signUpCount=5),
                self.event(2, "Too early", 22),  # Monday evening, still last week
                self.event(3, "Raid night", 25),
            ],
            [
                self.event(4, "Hyjal alts 20 Man", 23),
                self.event(5, "Guild meeting", 28),
                self.event(6, "Barrow 10 Man", 29),  # Monday evening, last day of the week
                self.event(7, "Hyjal 20 Man", 30),  # next week
                self.event(8, "Onyxia", 27),
                {"id": str(10**17 + 9), "title": "No date"},
            ],
        ]
        log = []

        def fetch(server, key, page):
            log.append((server, key, page))
            return dict(pages=2, currentPage=page, postedEvents=pages[page - 1])

        def load(event_id):
            log.append(event_id)
            if event_id.endswith("8"):
                raise rh.RaidHelperError("gone")
            extra = {"description": "Barrow Deeps"} if event_id.endswith("3") else {}
            return dict(id=event_id, channelName="raids", signUps=[{}, {}], **extra)

        return fetch, load, log

    def find(self):
        import raid_helper_find as finder

        fetch, load, log = self.server()
        with mock.patch("raid_helper_find.time.sleep"):
            return finder.find_week(self.WEEK, self.SERVER, "KEY", config(), fetch, load), log

    def test_only_the_weeks_events_with_their_raids(self):
        found, log = self.find()
        self.assertEqual(
            [(e["title"], e["date"].day, e["raid"], e["suggested"]) for e in found],
            [
                ("Hyjal Tuesday/Wednesday 20 Man", 22, "20", True),
                ("Hyjal alts 20 Man", 22, "20", False),
                ("Raid night", 24, "10", True),  # told by its description
                ("Onyxia", 26, "40", False),
                ("Guild meeting", 27, None, False),
                ("Barrow 10 Man", 28, "10", True),
            ],
        )
        self.assertEqual(found[1]["problem"], "same raid and day as another event")
        self.assertEqual(found[3]["problem"], "could not be loaded")
        self.assertEqual((found[0]["signups"], found[0]["channel"]), (2, "raids"))
        self.assertEqual(log[:2], [(self.SERVER, "KEY", 1), (self.SERVER, "KEY", 2)])
        self.assertEqual(len(log), 2 + 6)  # nothing outside the week is loaded

    def test_paging_and_bad_answers(self):
        import raid_helper_find as finder

        empty = dict(pages=0, currentPage=0, postedEvents=[])
        self.assertEqual(finder.list_events("1", "k", lambda *a: empty), [])
        # A server that ignores the page number must not be read forever.
        same = dict(pages=99, postedEvents=[{"id": "5"}])
        with mock.patch("raid_helper_find.time.sleep"):
            self.assertEqual(finder.list_events("1", "k", lambda *a: same), [{"id": "5"}])
        for bad in (None, [], {"status": "failed", "reason": "wrong key"}):
            with self.assertRaisesRegex(rh.RaidHelperError, "did not send a list"):
                finder.list_events("1", "k", lambda *a, bad=bad: bad)

    def test_request_and_errors(self):
        import io
        from urllib.error import HTTPError

        import raid_helper_find as finder

        opener = mock.Mock()
        opener.open.return_value = io.BytesIO(b'{"postedEvents": []}')
        with (
            mock.patch("raid_helper_find.build_opener", return_value=opener) as build,
            mock.patch("raid_helper_find.time.sleep"),
        ):
            finder.fetch_page(self.SERVER, "SECRET", 3)
            request = opener.open.call_args.args[0]
            self.assertEqual(
                request.full_url, f"https://raid-helper.xyz/api/v4/servers/{self.SERVER}/events"
            )
            self.assertEqual(request.get_header("Authorization"), "SECRET")
            self.assertEqual(request.get_header("Page"), "3")
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(type(build.call_args.args[0]).__name__, "NoRedirect")
            for code, text, tries in (
                (401, "refused the API key", 1),
                (404, "does not know this server", 1),
                (429, "busy", 3),
                (500, "error 500", 1),
            ):
                opener.open.reset_mock()
                opener.open.side_effect = HTTPError("SECRET", code, "SECRET", {}, None)
                with self.assertRaisesRegex(rh.RaidHelperError, text) as caught:
                    finder.fetch_page(self.SERVER, "SECRET", 1)
                self.assertNotIn("SECRET", str(caught.exception))
                self.assertEqual(opener.open.call_count, tries)

    def test_settings_and_credentials(self):
        import raid_helper_find as finder

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data" / "s.json"
            self.assertEqual(finder.load_settings(path), {"api_key": "", "server_id": ""})
            finder.save_settings("KEY", self.SERVER, path)
            self.assertEqual(
                finder.load_settings(path), {"api_key": "KEY", "server_id": self.SERVER}
            )
            path.write_text("[broken")
            self.assertEqual(finder.load_settings(path)["api_key"], "")
        self.assertEqual(
            finder.check_credentials(" KEY ", f" {self.SERVER}\n"), ("KEY", self.SERVER)
        )
        for key, server in (("", self.SERVER), ("a b", self.SERVER), ("KEY", "my server")):
            with self.assertRaises(rh.RaidHelperError):
                finder.check_credentials(key, server)
        self.assertEqual(finder.server_id_of(None), "")
        self.assertEqual(
            finder.server_id_of({"event_sources": {"n1_20": {"server_id": self.SERVER}}}),
            self.SERVER,
        )

    def test_button_is_shown_but_off_and_the_window_fills_setup(self):
        import time

        try:
            import tkinter as tk

            import raid_helper_find as finder
            from raid_gui import RaidApp
            from raid_helper_find_ui import FindRaidsDialog
        except ImportError as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"No graphical display: {e}")
        self.addCleanup(root.destroy)
        app = RaidApp(root)
        self.assertEqual(app.find_raids_button.cget("text"), "Find this week's raids…")
        self.assertEqual(str(app.find_raids_button["state"]), "disabled")
        found, _ = self.find()
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(finder, "SETTINGS_PATH", Path(tmp) / "s.json"),
            mock.patch.object(finder, "current_week", return_value=self.WEEK),
            mock.patch.object(finder, "find_week", return_value=found) as search,
            mock.patch("raid_helper_find_ui.messagebox.showerror") as error,
        ):
            dialog = FindRaidsDialog(app, 14)
            self.assertEqual(dialog.week.get(), "Tue Dec 22 – Mon Dec 28, 2026 (this week)")
            dialog.find()  # no key yet
            error.assert_called_once()
            search.assert_not_called()
            error.reset_mock()
            dialog.key.set("KEY")
            dialog.server.set(self.SERVER)
            dialog.find()
            deadline = time.monotonic() + 10
            while dialog.busy and time.monotonic() < deadline:
                root.update()
                time.sleep(0.01)
            self.assertEqual(search.call_args.args[:3], (self.WEEK, self.SERVER, "KEY"))
            self.assertEqual(finder.load_settings()["api_key"], "KEY")
            self.assertEqual([e["raid"] for e in dialog.ticked()], ["20", "10", "10"])
            # The second Hyjal that night cannot be used with the first.
            second = found[1]["id"]
            dialog.ticks[second].set(True)
            dialog.use()
            error.assert_called_once()
            self.assertTrue(dialog.window.winfo_exists())
            dialog.ticks[second].set(False)
            app.raid_choices = {"old": "20"}
            dialog.use()
            self.assertFalse(dialog.window.winfo_exists())
            self.assertEqual(
                app.event_text.get("1.0", "end").split(),
                [finder.EVENT_LINK + found[i]["id"] for i in (0, 2, 5)],
            )
            self.assertEqual(app.raid_choices, {})


class ReusedWindows(unittest.TestCase):
    """Windows made once at startup must follow the app to another monitor."""

    def setUp(self):
        try:
            import tkinter as tk
        except ImportError as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"No graphical display: {e}")
        self.addCleanup(self.root.destroy)

    def test_report_windows_open_where_the_app_is_now(self):
        from raid_gui import RaidApp

        app = RaidApp(self.root)
        self.root.update()
        app.result = {"rosters": []}
        app.render_comparison = mock.Mock()
        second = (3000, 100, 1600, 900)
        for name, win in app.result_windows.items():
            with mock.patch("raid_gui_layout.monitor_work_area", return_value=second):
                app.open_result_window(name)
            size, x, y = win.geometry().split("+")
            self.assertGreaterEqual(int(x), 3000, name)
            self.assertGreaterEqual(int(y), 100, name)
            self.assertNotEqual(win.state(), "withdrawn")
            # An open window is not moved again, only raised.
            with mock.patch("raid_gui_layout.fit_window") as fit:
                app.open_result_window(name)
                fit.assert_not_called()
                # A closed one is placed anew and keeps its size.
                win.withdraw()
                app.open_result_window(name)
                self.assertEqual(fit.call_args.args[1], tuple(map(int, size.split("x"))))

    def test_owner_is_the_nearest_window_on_screen(self):
        import tkinter as tk

        from raid_gui_layout import owner_of, target_monitor

        self.root.geometry("600x400+0+0")
        self.root.update()
        hidden = tk.Toplevel(self.root)
        hidden.withdraw()
        self.assertIs(owner_of(tk.Toplevel(hidden)), self.root)
        # A minimized app still decides the monitor, but there is nothing to centre over.
        owner = mock.Mock()
        owner.state.return_value = "iconic"
        with mock.patch("raid_gui_layout.monitor_work_area", return_value=(9, 9, 9, 9)) as area:
            self.assertEqual(target_monitor(hidden, owner), ((9, 9, 9, 9), None))
            area.assert_called_once_with(owner)


class FakeGitHub:
    """A small stand-in for the parts of GitHub's Contents API the team store uses."""

    def __init__(self, repo="guild/rosters", token="secret", push=True, branch=None):
        import base64
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import parse_qs, unquote, urlparse

        self.repo, self.token, self.push, self.branch = repo, token, push, branch
        self.files = {}
        self.requests = []
        self.conflicts = 0  # answer this many writes with 409 first
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, status, body=b"", kind="application/json"):
                if not isinstance(body, bytes):
                    body = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def route(self):
                url = urlparse(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                outer.requests.append((self.command, unquote(url.path), query))
                if self.headers.get("Authorization") != f"Bearer {outer.token}":
                    self.send(401, {"message": "Bad credentials"})
                    return None
                prefix = f"/repos/{outer.repo}"
                if not url.path.startswith(prefix):
                    self.send(404, {"message": "Not Found"})
                    return None
                return unquote(url.path[len(prefix) :]), query

            def do_GET(self):
                got = self.route()
                if got is None:
                    return
                path, query = got
                if path == "":  # the repository itself; GitHub ignores ?ref= here
                    self.send(200, {"full_name": outer.repo, "permissions": {"push": outer.push}})
                    return
                if path.startswith("/branches/"):
                    known = path[len("/branches/") :] == (outer.branch or "main")
                    self.send(200 if known else 404, {"message": "" if known else "Not Found"})
                    return
                if outer.branch and query.get("ref") not in (None, outer.branch):
                    self.send(404, {"message": "No commit found for the ref " + query["ref"]})
                    return
                rel = path[len("/contents/") :].strip("/") if path.startswith("/contents") else ""
                if rel in outer.files:
                    raw = "raw" in self.headers.get("Accept", "")
                    if raw:
                        self.send(200, outer.files[rel], "application/vnd.github.raw+json")
                    else:
                        encoded = base64.b64encode(outer.files[rel]).decode()
                        self.send(200, {"name": rel.rsplit("/", 1)[-1], "content": encoded})
                    return
                listing = {}
                for name in outer.files:
                    if rel == "" or name.startswith(rel + "/"):
                        rest = name[len(rel) + 1 :] if rel else name
                        head, _, tail = rest.partition("/")
                        listing[head] = "dir" if tail else "file"
                if not listing:
                    self.send(404, {"message": "Not Found"})
                    return
                self.send(
                    200,
                    [
                        {"name": n, "type": t, "path": f"{rel}/{n}".lstrip("/")}
                        for n, t in sorted(listing.items())
                    ],
                )

            def do_PUT(self):
                got = self.route()
                if got is None:
                    return
                path, _ = got
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if not outer.push:
                    self.send(403, {"message": "Resource not accessible by personal access token"})
                    return
                if outer.conflicts:
                    outer.conflicts -= 1
                    self.send(409, {"message": "is at abc but expected def"})
                    return
                if outer.branch and body.get("branch") not in (None, outer.branch):
                    self.send(404, {"message": "Branch not found"})
                    return
                rel = path[len("/contents/") :]
                if rel in outer.files and not body.get("sha"):
                    self.send(422, {"message": 'Invalid request.\n\n"sha" wasn\'t supplied.'})
                    return
                outer.files[rel] = base64.b64decode(body["content"])
                self.send(201, {"content": {"path": rel}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class TeamGitHubStore(TeamFixture, unittest.TestCase):
    """Team files kept in a private GitHub repository (against a local stand-in server)."""

    def setUp(self):
        super().setUp()
        self.fake = FakeGitHub()
        self.addCleanup(self.fake.close)
        self.store = self.new_store()
        self.repo = self.team.TeamRepo(self.store)

    def new_store(self, **overrides):
        args = dict(repo="guild/rosters", token="secret", branch="", api=self.fake.url)
        args.update(overrides)
        return self.team.GitHubStore(**args)

    def test_check_accepts_a_good_token_and_explains_bad_ones(self):
        self.store.check()
        for kwargs, words in (
            (dict(token="wrong"), "rejected the access token"),
            (dict(repo="guild/other"), "could not find"),
            (dict(repo="not a repo"), "owner/name"),
            (dict(token=""), "access token"),
        ):
            with self.assertRaisesRegex(self.team.TeamError, words, msg=str(kwargs)):
                self.new_store(**kwargs).check()
        self.fake.push = False
        with self.assertRaisesRegex(self.team.TeamError, "only read"):
            self.store.check()

    def test_mistyped_branch_is_reported_instead_of_looking_empty(self):
        self.fake.branch = "rosters"
        self.new_store(branch="rosters").check()
        bad = self.new_store(branch="rostres")
        self.assertEqual(self.team.TeamRepo(bad).weeks(), [])  # a listing alone cannot tell
        with self.assertRaisesRegex(self.team.TeamError, "no branch named rostres"):
            bad.check()

    def test_refresh_downloads_only_new_rosters(self):
        settings = dict(backend="github", repo="guild/rosters", token="secret", branch="")
        self.addCleanup(self.team._github_stores.clear)
        with (
            mock.patch.object(self.team, "GITHUB_API", self.fake.url),
            mock.patch.object(
                self.team.GitHubStore.__init__, "__defaults__", ("", self.fake.url, 20)
            ),
        ):
            self.team.save_proposal(self.repo, self.build(), "Ann", "one")
            self.team.open_repo(settings).proposals(self.week)
            self.team.save_proposal(self.repo, self.build(), "Bea", "two")
            self.fake.requests.clear()
            found, _ = self.team.open_repo(settings).proposals(self.week)
        self.assertEqual(len(found), 2)
        reads = [path for method, path, _ in self.fake.requests if path.endswith(".json")]
        self.assertEqual(len(reads), 1, reads)
        self.assertIn("two", reads[0])

    def test_unreachable_github_is_a_plain_message(self):
        dead = self.new_store(api="http://127.0.0.1:9", timeout=2)
        with self.assertRaisesRegex(self.team.TeamError, "Cannot reach GitHub"):
            dead.check()

    def test_files_are_created_once_and_never_replaced(self):
        first = self.store.create("weeks/2026-12-22/a.json", b"1")
        self.assertEqual(first, "weeks/2026-12-22/a.json")
        with self.assertRaises(FileExistsError):
            self.store.create("weeks/2026-12-22/a.json", b"2")
        self.assertEqual(self.fake.files["weeks/2026-12-22/a.json"], b"1")
        self.assertEqual(
            self.store.create("weeks/2026-12-22/a.json", b"3", unique=True),
            "weeks/2026-12-22/a-2.json",
        )
        self.assertEqual(
            self.store.create("weeks/2026-12-22/a.json", b"4", unique=True),
            "weeks/2026-12-22/a-3.json",
        )
        self.assertEqual(self.fake.files["weeks/2026-12-22/a.json"], b"1")
        for bad in ("../x.json", "a/../x.json", "a\\b.json", "C:/x.json", "/etc/x"):
            with self.assertRaises(self.team.TeamError, msg=bad):
                self.store.create(bad, b"x")

    def test_listing_reading_and_empty_repository(self):
        self.assertEqual(self.store.listdir("weeks"), [])  # nothing yet: not an error
        self.assertEqual(self.store.listdirs("weeks"), [])
        self.store.create("weeks/2026-12-22/week.json", b"{}")
        self.store.create("weeks/2026-12-22/proposals/b.json", b"B")
        self.store.create("weeks/2026-12-22/proposals/a.json", b"A")
        self.fake.files["weeks/2026-12-22/proposals/.hidden.json"] = b"x"
        self.fake.files["weeks/2026-12-22/proposals/c.json.part"] = b"x"
        self.assertEqual(self.store.listdirs("weeks"), ["2026-12-22"])
        self.assertEqual(self.store.listdir("weeks/2026-12-22"), ["week.json"])
        self.assertEqual(self.store.listdir("weeks/2026-12-22/proposals"), ["a.json", "b.json"])
        fresh = self.new_store()  # a different officer's computer
        self.assertEqual(fresh.read("weeks/2026-12-22/proposals/b.json"), b"B")
        with self.assertRaisesRegex(self.team.TeamError, "was not found"):
            fresh.read("weeks/2026-12-22/proposals/nope.json")

    def test_written_files_are_remembered_instead_of_fetched_again(self):
        fresh = self.new_store()
        fresh.create("weeks/2026-12-22/a.json", b"1")
        before = len(self.fake.requests)
        self.assertEqual(fresh.read("weeks/2026-12-22/a.json"), b"1")
        self.assertEqual(fresh.read("weeks/2026-12-22/a.json"), b"1")
        self.assertEqual(len(self.fake.requests), before)
        other = self.new_store()
        other.read("weeks/2026-12-22/a.json")
        other.read("weeks/2026-12-22/a.json")
        self.assertEqual(len(self.fake.requests), before + 1)

    def test_a_simultaneous_commit_is_retried(self):
        self.fake.conflicts = 2
        with mock.patch("raid_team.time.sleep"):
            self.assertEqual(
                self.store.create("weeks/2026-12-22/a.json", b"1"), "weeks/2026-12-22/a.json"
            )
        self.fake.conflicts = 50
        with (
            mock.patch("raid_team.time.sleep"),
            self.assertRaisesRegex(self.team.TeamError, "busy"),
        ):
            self.store.create("weeks/2026-12-22/b.json", b"1")

    def test_a_token_without_write_permission_says_what_to_change(self):
        self.fake.push = False
        with self.assertRaisesRegex(self.team.TeamError, "Read and write"):
            self.store.create("weeks/2026-12-22/a.json", b"1")

    def test_expired_token_mid_session(self):
        self.fake.token = "rotated"
        with self.assertRaisesRegex(self.team.TeamError, "new team code"):
            self.store.listdir("weeks")

    def test_branch_is_used_for_reads_and_writes(self):
        self.fake.branch = "rosters"
        good = self.new_store(branch="rosters")
        good.create("weeks/2026-12-22/a.json", b"1")
        self.assertEqual(good.listdir("weeks/2026-12-22"), ["a.json"])
        bad = self.new_store(branch="nope")
        with self.assertRaisesRegex(self.team.TeamError, "branch nope"):
            bad.create("weeks/2026-12-22/b.json", b"1")

    def test_open_repo_picks_the_store_from_the_settings(self):
        settings = dict(backend="github", repo="guild/rosters", token="secret", branch="")
        with mock.patch.object(self.team, "GITHUB_API", self.fake.url):
            repo = self.team.open_repo(settings)
        self.assertIsInstance(repo.store, self.team.GitHubStore)
        with mock.patch.object(self.team, "GITHUB_API", self.fake.url):
            with self.assertRaises(self.team.TeamError):
                self.team.open_repo(dict(settings, token="wrong"))
        (self.tmp / "shared").mkdir()
        folder = self.team.open_repo(dict(backend="folder", folder=str(self.tmp / "shared")))
        self.assertIsInstance(folder.store, self.team.FolderStore)

    def test_whole_team_flow_over_github(self):
        author = self.build()
        self.swap_in_bench(author)
        name = self.team.save_proposal(self.repo, author, "Ann", "over github")
        later = self.team.save_proposal(self.repo, author, "Bob", "second")
        self.assertEqual(self.repo.weeks(), [self.week])
        # A second officer's computer: its own store object, nothing cached.
        officer = self.team.TeamRepo(self.new_store())
        found, problems = officer.proposals(self.week)
        self.assertEqual((len(found), problems), (2, []))
        info = officer.week_info(self.week)
        self.assertEqual(len(info["signups"]), len(author.rows))
        doc = officer.load_proposal(self.week, name)
        other = self.build()
        report = self.team.import_proposal(other, doc, name)
        self.assertEqual((report["placed"], report["total"]), (20, 20))
        self.assertEqual(self.seats(other), self.seats(author))
        officer.set_final(self.week, later, "Ceredwyn")
        officer.set_final(self.week, None, "Ceredwyn")
        officer.set_final(self.week, name, "Ceredwyn")
        self.assertEqual(self.repo.current_final(self.week)["proposal"], name)
        self.assertEqual(len(self.repo.finals(self.week)[0]), 3)
        with self.assertRaises(self.team.TeamError):
            officer.set_final(self.week, "missing.json", "Ceredwyn")
        self.assertEqual(
            sorted(k for k in self.fake.files if k.endswith("week.json")),
            [f"weeks/{self.week}/week.json"],
        )

    def test_archiving_over_github(self):
        from datetime import date

        week = "2026-12-15"
        self.assertEqual(self.repo.archived_weeks(), set())  # no archive folder yet
        self.repo.set_archived(week, True, "Ann", today=date(2026, 12, 23))
        officer = self.team.TeamRepo(self.new_store())
        self.assertEqual(officer.archived_weeks(), {week})
        officer.set_archived(week, False, "Bob")
        self.assertEqual(self.repo.archived_weeks(), set())

    def test_the_token_is_only_sent_as_a_header(self):
        self.store.create("weeks/2026-12-22/a.json", b"1")
        self.assertTrue(all("secret" not in path for _, path, _ in self.fake.requests))


class Onyxia(unittest.TestCase):
    """40 players, no lockout against the other raids, optional splits, own attendance."""

    SPECS = (
        [("tank", "warrior", "protection")] * 4
        + [("healer", "priest", "holy")] * 4
        + [("healer", "shaman", "restoration")] * 4
        + [("dps", "mage", "fire"), ("dps", "rogue", "combat"), ("dps", "hunter", "marksmanship")]
        * 20
    )

    def rows(self, count, **marks):
        return [row(i, *spec, **marks) for i, spec in enumerate(self.SPECS[:count], 1)]

    def build(self, rows, starts=(), split=None, limit=3):
        import raid_types

        c = config()
        c["solver"].update(time_limit_seconds=limit, workers=2)
        c = raid_types.with_onyxia(c, split)
        sources = {
            k: dict(event_id=str(i), date="2026-12-22", **({"start": s} if s else {}))
            for i, (k, s) in enumerate(starts, 1)
        }
        request = dict(config=c, events=[], snapshot=dict(rows=rows, event_sources=sources))
        return run(request), request

    def seats(self, result):
        seats = {}
        for r in result["rosters"]:
            if not r["cancelled"]:
                seats[r["night_key"], r["raid_type"], r["run"]] = {
                    m["player_id"] for m in r["members"]
                }
        return seats

    def test_title_wins_over_size_and_start_time_is_kept(self):
        raids = config()["raids"]
        for title in ("Onyxia", "Tuesday Ony!", "Onyxia Splits 20 Man", "ONYXIA 40 man"):
            self.assertEqual(rh.raid_of({"title": title}, raids), "40", title)
        self.assertEqual(rh.raid_of({"title": "Hyjal Summit 20 Man (Ony after)"}, raids), "20")
        self.assertEqual(rh.raid_of({"title": "Colony 10 Man"}, raids), "10")
        self.assertEqual(rh.start_of({"startTime": "1782172800"}), 1782172800)
        self.assertIsNone(rh.start_of({"date": "22-12-2026"}))

    def test_same_night_raids_share_players_unless_they_start_together(self):
        rows = self.rows(45, n1_20="yes", n1_40="yes")
        result, request = self.build(rows, [("n1_20", 1000), ("n1_40", 9000)])
        seats = self.seats(result)
        self.assertEqual(
            {k: len(v) for k, v in seats.items()}, {("n1", "20", 1): 20, ("n1", "40", 1): 40}
        )
        self.assertGreaterEqual(len(seats["n1", "20", 1] & seats["n1", "40", 1]), 15)
        ony = next(r for r in result["rosters"] if r["raid_type"] == "40" and not r["cancelled"])
        self.assertTrue(2 <= ony["roles"]["tank"] <= 3 and 6 <= ony["roles"]["healer"] <= 7)
        # Night 2 has no Onyxia signups, so nothing is reported as cancelled there.
        self.assertFalse(
            [r for r in result["rosters"] if r["raid_type"] == "40" and r["night_key"] == "n2"]
        )
        # First raid / both raids only look at Barrow Deeps and Hyjal Summit.
        self.assertEqual(result["metrics"]["placed"], 20)
        self.assertEqual(result["metrics"]["eligible"], 45)
        self.assertEqual(sum(p["separate"]["40"] for p in result["players"]), 40)
        both = next(p for p in result["players"] if p["separate"]["40"] and p["placed"])
        self.assertIn("Hyjal", both["nights"]["n1"])
        self.assertIn("Onyxia", both["nights"]["n1"])

        editor = RosterEditor(result, request)
        self.assertEqual(editor.current["structural_warnings"], [])
        benched = {pid for _, ids in editor.bench_groups("n1") for pid in ids}
        self.assertEqual(benched, set(editor.bench("n1")))
        self.assertGreaterEqual(len(benched), 25)  # 25 outside Hyjal at least

        same, _ = self.build(rows, [("n1_20", 1000), ("n1_40", 1000)])
        seats = list(self.seats(same).values())
        self.assertEqual(sum(map(len, seats)), len(set().union(*seats)))
        self.assertEqual(same["clashes"], [["n1_20", "n1_40"]])

    def test_editor_seats_a_player_in_onyxia_without_leaving_the_other_raid(self):
        rows = self.rows(45, n1_20="yes", n1_40="yes")
        result, request = self.build(rows, [("n1_20", 1000), ("n1_40", 9000)])
        editor = RosterEditor(result, request)
        hyjal = {p for k, ms in editor.layout.items() if k[1] == "20" for p, _ in ms}
        # Bench one Onyxia DPS who is also in Hyjal: Hyjal is untouched, and back again.
        party, pid = next(
            (k, p)
            for k, ms in editor.layout.items()
            if k[1] == "40"
            for p, r in ms
            if r == "dps" and p in hyjal
        )
        bench = ("n1", None, None)
        editor.move(pid, party, bench)
        self.assertEqual(editor.seats()[pid], [("n1", "20")])
        self.assertIn(pid, editor.bench("n1"))
        editor.move(pid, bench, party)
        self.assertEqual(sorted(editor.seats()[pid]), [("n1", "20"), ("n1", "40")])
        # The same roster breaks a rule once both raids start at the same time.
        result["event_sources"]["n1_40"]["start"] = 1000
        clashing = RosterEditor(result, request)
        self.assertIn("at the same time", " ".join(clashing.current["warnings"]))
        with self.assertRaisesRegex(ValueError, "already assigned to a raid that night"):
            clashing.result()

    def test_splits_fill_as_many_groups_as_possible(self):
        result, request = self.build(self.rows(45, n1_40="yes"), split=20)
        seats = self.seats(result)
        self.assertEqual(
            {k: len(v) for k, v in seats.items()}, {("n1", "40", 1): 20, ("n1", "40", 2): 20}
        )
        self.assertFalse(seats["n1", "40", 1] & seats["n1", "40", 2])
        for r in result["rosters"]:
            if not r["cancelled"]:
                self.assertTrue(2 <= r["roles"]["tank"] <= 3, r["roles"])
                self.assertTrue(4 <= r["roles"]["healer"] <= 7, r["roles"])
        self.assertEqual(result["metrics"]["eligible"], 0)
        self.assertEqual(sum(not p["separate"]["40"] for p in result["players"]), 5)
        editor = RosterEditor(result, request)
        self.assertEqual(len(editor.active), 2)
        from raid_reporting import readable_report

        report = readable_report(result)
        self.assertIn("40/45 players in Onyxia", report)
        # An odd size works too: the last party is simply short.
        odd, _ = self.build(self.rows(30, n1_40="yes"), split=13)
        self.assertEqual([len(v) for v in self.seats(odd).values()], [13, 13])

    def test_additional_raid_plans_the_missing_onyxia_seats(self):
        import raid_types
        from raid_gui_worker import prepare

        rows = self.rows(45, n1_40="yes")
        no_tanks = [r for r in rows if r["role"] != "tank"][:39]  # nobody can tank
        result, request = self.build(no_tanks, [("n1_40", 9000)])
        self.assertFalse(self.seats(result))
        ctx = prepare(request)
        plan = rr.calculate(ctx["players"], ctx["cfg"], result["rosters"], lambda *a, **k: None)
        self.assertEqual([r["role"] for r in plan["recruits"]], ["tank", "tank"])
        self.assertEqual(plan["recruits"][0]["availability"], ["n1_40"])
        self.assertIn("Extra Onyxia", plan["message"])
        added = validate_recruits(plan["recruits"], no_tanks)
        self.assertEqual(len(added), 41)
        self.assertTrue(raid_types.is_separate(plan["raid_type"]))

    def test_raid_is_found_in_the_event_details(self):
        raids = config()["raids"]
        for event, expected in (
            (dict(title="Tuesday raid", description="**Hyjal Summit**, bring pots"), "20"),
            (dict(title="Raid night", description="Barrow Deeps, need 20 players online"), "10"),
            (dict(title="Raid night", description="This is a 20-man, be on time"), "20"),
            (dict(title="Raid night", description="Onyxia in 20 man splits"), "40"),
            (dict(title="Raid night", description="Hyjal, then Onyxia after"), "20"),
            (dict(title="Hyjal tonight"), "20"),
            (dict(title="Barrow run", description="Hyjal is on Sunday"), "10"),
            (
                dict(
                    title="Raid night",
                    description="Kill bosses, collect loot",
                    channelName="dec-22-tues-9pm-est-20s",
                ),
                "20",
            ),
            (dict(title="Raid night", description="Barrow or Hyjal", channelName="ony_run"), "40"),
        ):
            self.assertEqual(rh.raid_of(event, raids), expected, event)
        for event in (
            dict(title="Raid night"),
            dict(title="Raid night", description="Barrow or Hyjal, we vote. Ceremony at 9"),
            dict(title="Raid night", description=None, channelName="dec-22-tues"),
        ):
            with self.assertRaisesRegex(rh.RaidHelperError, "title or description"):
                rh.raid_of(event, raids)
        event = dict(id="1", title="Raid night", date="22-12-2026", description="Hyjal", signUps=[])
        _, summary, _ = rh.events_to_rows([event], config())
        self.assertIn("raid found in the description", summary[-1])

    def test_app_asks_which_raid_an_unclear_event_is_for(self):
        """Through the real background process: ask, run again, remember, forget."""
        import time

        try:
            import tkinter as tk

            from raid_choice_ui import RaidChoiceDialog
            from raid_gui import RaidApp
        except ImportError as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"No graphical display: {e}")

        def pump(app):
            deadline = time.monotonic() + 60
            while app.running and time.monotonic() < deadline:
                app.handle_messages()
                root.update()
                time.sleep(0.02)
            self.assertFalse(app.running)

        with tempfile.TemporaryDirectory() as tmp:
            refs = []
            for i, day in ((71, "22-12-2026"), (72, "27-12-2026")):
                path = Path(tmp) / f"{i}.json"
                signup = dict(name="Ana", userId="9" * 18, className="Mage", specName="Fire")
                event = dict(
                    id=str(i),
                    title="Raid night",
                    date=day,
                    description="Bring pots",
                    channelName="raids",
                    signUps=[dict(signup, roleName="DPS")],
                )
                path.write_text(json.dumps(event))
                refs.append(str(path))
            try:
                app = RaidApp(root)
                app.clear_events()
                app.event_text.insert("1.0", "\n".join(refs))
                done, failed = mock.Mock(), mock.Mock()
                with (
                    mock.patch("raid_choice_ui.ask_raids", return_value=None) as ask,
                    mock.patch("raid_gui.messagebox.showerror") as error,
                ):
                    # Cancelling keeps everything as it was.
                    app.load_team_signups(done=done, failed=failed)
                    pump(app)
                    self.assertEqual([e["id"] for e in ask.call_args.args[1]], ["71", "72"])
                    self.assertEqual(ask.call_args.args[1][0]["description"], "Bring pots")
                    failed.assert_called_once()
                    done.assert_not_called()
                    self.assertEqual(app.raid_choices, {})
                    self.assertIn("Cancelled", app.status.get())

                    # The picks are used at once and remembered for the next load.
                    ask.return_value = {"71": "20", "72": "40"}
                    app.load_team_signups(done=done, failed=failed)
                    pump(app)
                    done.assert_called_once()
                    self.assertEqual(set(app.team_base[0]["event_sources"]), {"n1_20", "n2_40"})
                    self.assertEqual(app.team_base[1], app.request())
                    app.load_team_signups(done=done, failed=failed)
                    pump(app)
                    self.assertEqual((done.call_count, ask.call_count), (2, 2))
                    error.assert_not_called()

                    # Clear forgets them, and a pick that cannot work is not remembered.
                    app.clear_events()
                    self.assertEqual(app.raid_choices, {})
                    second = Path(refs[1])
                    second.write_text(second.read_text().replace("27-12", "22-12"))
                    app.event_text.insert("1.0", "\n".join(refs))
                    ask.return_value = {"71": "20", "72": "20"}
                    app.load_team_signups(done=done, failed=failed)
                    pump(app)
                    error.assert_called_once()
                    self.assertEqual(app.raid_choices, {})

                events = ask.call_args.args[1]
                dialog = RaidChoiceDialog(root, events, app.cfg["raids"])
                self.assertEqual(str(dialog.ok["state"]), "disabled")
                dialog.choices["71"].set("10")
                dialog.update()
                self.assertEqual(str(dialog.ok["state"]), "disabled")
                dialog.choices["72"].set("40")
                dialog.update()
                self.assertEqual(str(dialog.ok["state"]), "normal")
                root.update()
                dialog.accept()
                self.assertEqual(dialog.result, {"71": "10", "72": "40"})
            finally:
                root.destroy()

    def test_any_day_of_the_week(self):
        import raid_types

        c = config()
        c["solver"].update(time_limit_seconds=2, workers=2)
        self.assertEqual(
            list(raid_types.night_keys(c).items()),
            list(
                zip(("n1", "n1b", "n1c", "n1d", "n1e", "n2", "n2g"), raid_types.WEEK, strict=True)
            ),
        )

        def event(i, title, day, count):
            specs = [("Protection", "Tanks", "Warrior")] * 3 + [("Holy", "Healers", "Priest")] * 7
            specs += [("Fire", "DPS", "Mage")] * 40
            return dict(
                id=str(i),
                title=title,
                date=day,
                signUps=[
                    dict(name=f"P{k}", userId=str(10**17 + k), className=x, specName=s, roleName=r)
                    for k, (s, r, x) in enumerate(specs[:count])
                ],
            )

        core = event(1, "Hyjal 20 Man", "22-12-2026", 30)
        with tempfile.TemporaryDirectory() as tmp:
            for day, key, name in (
                ("24-12-2026", "n1c", "Thursday"),
                ("28-12-2026", "n2g", "Monday"),
            ):
                refs = []
                for ev in (core, event(2, "Onyxia", day, 39)):
                    path = Path(tmp) / f"{ev['id']}.json"
                    path.write_text(json.dumps(ev))
                    refs.append(str(path))
                pug = dict(
                    name="Pug",
                    role="dps",
                    **{"class": "mage"},
                    spec="fire",
                    availability=["any_40"],
                )
                request = dict(config=c, events=refs, recruits=[pug])
                result = run(request)
                running = {(r["night"], r["raid_type"]) for r in result["rosters"] if r["members"]}
                self.assertIn((name, "40"), running)  # full only thanks to the PUG
                # Barrow Deeps and Hyjal are not shown as cancelled on the Onyxia-only day.
                self.assertEqual(
                    [r["raid_type"] for r in result["rosters"] if r["night_key"] == key], ["40"]
                )
                self.assertTrue(RosterEditor(result, request).bench(key) == [])
                self.assertEqual(list(result["night_names"]), sorted(result["night_names"]))
                # Parse Night in Onyxia finds the day by itself.
                mode = dict(enabled=True, night="any", raid_type="40", weight=10)
                fitted = raid_types.for_events(dict(c, parse_night=mode), result["event_sources"])
                self.assertEqual(fitted["parse_night"]["night"], key)

    def event(self, i, title, day, count, tanks=3):
        kinds = [("Protection", "Tanks", "Warrior")] * tanks
        kinds += [("Holy", "Healers", "Priest")] * (2 * tanks)
        kinds += [("Fire", "DPS", "Mage")] * 40
        return dict(
            id=str(i),
            title=title,
            date=day,
            signUps=[
                dict(name=f"P{k}", userId=str(10**17 + k), className=c, specName=s, roleName=r)
                for k, (s, r, c) in enumerate(kinds[:count])
            ],
        )

    def solve_events(self, events, **request):
        c = config()
        c["solver"].update(time_limit_seconds=6, workers=2)
        with tempfile.TemporaryDirectory() as tmp:
            refs = []
            for ev in events:
                path = Path(tmp) / f"{ev['id']}.json"
                path.write_text(json.dumps(ev))
                refs.append(str(path))
            request = dict(config=c, events=refs, **request)
            return run(request), request

    def test_two_nights_only_when_the_title_says_so(self):
        tuesday, monday = date(2026, 12, 22), date(2026, 12, 28)
        for title, expected in (
            ("Hyjal Tuesday/Wednesday 20 Man", [1]),
            ("Hyjal Tues & Thurs", [2]),
            ("Hyjal tue-wed", [1]),
            ("Hyjal 20 man, two nights", [1]),
            ("Hyjal (2-night)", [1]),
            ("Hyjal 20 Man", []),
            ("Tuesday Hyjal", []),
            ("Wednesday Hyjal", []),
            ("Monolith Sunwell Frigate 20 Man", []),
            ("Hyjal 20 Man 2 tanks", []),
        ):
            self.assertEqual(rh.later_nights(title, tuesday), (expected, True), title)
        self.assertEqual(rh.later_nights("Hyjal Wed/Thu", tuesday), ([1], False))
        # The night after Monday belongs to the next lockout week.
        sources = {}
        rh.events_to_rows(
            [self.event(1, "Hyjal Mon/Tue", "28-12-2026", 3)], config(), event_sources=sources
        )
        self.assertEqual(list(sources), ["n2g_20"])
        self.assertNotIn("later_nights", sources["n2g_20"])
        self.assertEqual(monday.weekday(), 0)

    def test_any_raid_can_be_on_any_day(self):
        events = [
            self.event(1, "Barrow Deeps 10 Man", "24-12-2026", 10),
            self.event(2, "Hyjal 20 Man", "26-12-2026", 21),
        ]
        result, request = self.solve_events(events)
        running = {(r["night"], r["raid_type"]) for r in result["rosters"] if r["members"]}
        self.assertEqual(running, {("Thursday", "10"), ("Saturday", "20")})
        # Only this week's raids are listed: nothing on Tuesday or Sunday.
        self.assertEqual({r["night"] for r in result["rosters"]}, {"Thursday", "Saturday"})
        self.assertGreaterEqual(result["metrics"]["both"], 9)
        self.assertEqual(RosterEditor(result, request).current["structural_warnings"], [])

    def test_second_night_blocks_other_raids(self):
        from raid_attendance import export_snapshot, rotation_credits
        from raid_attendance_view import week_raids

        def week(title):
            return [
                self.event(1, title, "22-12-2026", 34, tanks=5),
                self.event(2, "Barrow Deeps 10 Man", "23-12-2026", 34, tanks=5),
            ]

        one, _ = self.solve_events(week("Hyjal 20 Man"))
        self.assertEqual(one["clashes"], [])
        self.assertGreater(one["metrics"]["both_possible"], 0)
        two, request = self.solve_events(week("Hyjal Tuesday/Wednesday 20 Man"))
        self.assertEqual(two["clashes"], [["n1_20", "n1b_10"]])
        self.assertEqual((two["metrics"]["both"], two["metrics"]["both_possible"]), (0, 0))
        seats = self.seats(two)
        self.assertFalse(seats["n1", "20", 1] & seats["n1b", "10", 1])
        hyjal = next(r for r in two["rosters"] if r["raid_type"] == "20")
        self.assertEqual(hyjal["night"], "Tuesday/Wednesday")
        # The editor refuses to give someone both, and history knows why they were out.
        editor = RosterEditor(two, request)
        benched = set(editor.bench("n1b"))
        self.assertFalse(benched & seats["n1", "20", 1])
        doubled = deepcopy(two)
        doubled["event_sources"]["n1_20"].pop("later_nights")
        loose = RosterEditor(doubled, request)
        self.assertTrue(set(loose.bench("n1b")) & seats["n1", "20", 1])
        wk, snap = export_snapshot(two)
        self.assertEqual(snap["events"]["n1_20"]["later_nights"], {"n1b": 1})
        history = {"weeks": {wk: snap}}
        barrow = next(r for r in week_raids(history, wk) if r["raid_type"] == "10")
        self.assertEqual(len(barrow["bench"]), 4)  # 34 signups for 30 seats
        credits = rotation_credits(history, "2026-12-29", ("10", "20", "40"))
        self.assertFalse([c for c in credits.values() if c.get("both")])

    def test_onyxia_only_clashes_with_a_second_night_at_the_same_time(self):
        import raid_types

        def rules(start):
            return raid_types.for_events(
                config(),
                {
                    "n1_20": dict(date="2026-12-22", start=1000, later_nights={"n1b": 1}),
                    "n1b_40": dict(date="2026-12-23", start=start),
                },
            )

        self.assertEqual(rules(1000 + 86400)["clashes"], [["n1_20", "n1b_40"]])
        self.assertEqual(rules(5000 + 86400)["clashes"], [])
        self.assertEqual(len(raid_types.solve_together(rules(1000 + 86400))), 1)
        self.assertEqual(len(raid_types.solve_together(rules(5000 + 86400))), 2)

    def test_pug_days(self):
        import raid_types

        base = dict(role="dps", **{"class": "mage"}, spec="fire")
        sources = {"n1c_10": {}, "n1e_10": {}, "n1_20": {}}
        rows = validate_recruits(
            [
                dict(base, name="A", availability=["any_10"]),
                dict(base, name="B", availability=["n1e_10", "n1_20"]),
            ],
            [],
            sources,
        )
        yes = [{k for k, v in r.items() if v == "yes" and k in sources} for r in rows]
        self.assertEqual(yes, [{"n1c_10", "n1e_10"}, {"n1e_10", "n1_20"}])
        with self.assertRaises(ValueError):
            validate_recruits([dict(base, name="C", availability=["bad"])], [], sources)
        text = raid_types.availability_text(config(), ["n1_20", "n1b_20", "any_40"])
        self.assertEqual(text, "Hyjal Summit (Tue, Wed), Onyxia (any day)")

    def test_summary_counts_unique_signups_and_raids_per_player(self):
        from raid_reporting import players_by_raid_count, players_signed_up

        events = [
            self.event(1, "Hyjal 20 Man", "22-12-2026", 26),
            self.event(2, "Barrow Deeps 10 Man", "24-12-2026", 12),
            self.event(3, "Onyxia", "26-12-2026", 39),
        ]
        pug = dict(name="Pug", role="dps", **{"class": "mage"}, spec="fire")
        result, _ = self.solve_events(events, recruits=[dict(pug, availability=["any_40"])])
        # Everyone is one person, however many events they signed up for; the PUG is not one.
        self.assertEqual(players_signed_up(result), 39)
        per_player = Counter(
            m["player_id"] for r in result["rosters"] if not r["cancelled"] for m in r["members"]
        )
        counts = players_by_raid_count(result)
        self.assertEqual(counts, [sum(n == k for n in per_player.values()) for k in (1, 2, 3)])
        self.assertEqual(sum(n * k for n, k in zip(counts, (1, 2, 3), strict=True)), 70)
        self.assertGreater(counts[2], 0)
        self.assertEqual(sum(counts), 40)  # the PUG has a seat
        # Raids that are not running do not count.
        for r in result["rosters"]:
            r["cancelled"] = True
        self.assertEqual(players_by_raid_count(result), [0, 0, 0])

    def test_once_per_week(self):
        result, _ = self.build(self.rows(45, n1_40="yes", n2_40="yes"), split=20, limit=15)
        seats = list(self.seats(result).values())
        self.assertEqual([len(s) for s in seats], [20, 20])
        self.assertFalse(seats[0] & seats[1])

    def test_split_size_limits(self):
        import raid_types

        self.assertEqual(raid_types.split_size(" 20 "), 20)
        for bad in ("", "abc", "5", "41", "-3"):
            with self.assertRaisesRegex(ValueError, "6 to 40"):
                raid_types.split_size(bad)
        for size in range(6, 41):
            rules = raid_types.onyxia_rules(size)
            self.assertLessEqual(rules["min_tanks"] + rules["min_healers"] + rules["min_dps"], size)

    def test_attendance_is_tracked_apart_from_the_other_raids(self):
        from raid_attendance import export_snapshot, rotation_awards, rotation_credits
        from raid_attendance_view import (
            separate_raids,
            week_raids,
            week_single_raid,
            week_unrostered,
        )

        rows = self.rows(45, n1_40="yes")
        uid = "1234567890123456{:02d}".format  # only Discord identities are recorded
        for i, r in enumerate(rows, 1):
            r["player"] = uid(i)
            if i <= 20:
                r["n1_20"] = "yes"
        result, _ = self.build(rows, [("n1_20", 1000), ("n1_40", 9000)])
        week, snap = export_snapshot(result)
        history = {"weeks": {week: snap}}
        self.assertEqual(separate_raids(history, week), ["40"])
        missed = {p["player_id"] for p in result["players"] if not p["separate"]["40"]}
        listed = week_unrostered(history, week, separate="40")
        self.assertEqual({p["name"] for p in listed}, {f"P{int(pid[-2:])}" for pid in missed})
        self.assertEqual({p["raids"] for p in listed}, {"Onyxia"})
        self.assertEqual(week_unrostered(history, week), [])  # the other 25 only wanted Onyxia
        self.assertFalse(
            [p for p in week_single_raid(history, week) if "Onyxia" in json.dumps(p, default=str)]
        )
        self.assertTrue(any(r["raid_type"] == "40" for r in week_raids(history, week)))
        credits = rotation_credits(history, "2026-12-29", ("10", "20", "40"))
        self.assertEqual({pid for pid, c in credits.items() if c.get("40")}, missed)
        for pid in missed:
            self.assertNotIn("both", credits[pid])
        awards = rotation_awards(
            {"40": 2, "20": 1, "both": 1},
            {"bench_rotation_40": 40, "bench_rotation_20": 20, "bench_rotation_both": 25},
            {"40"},
            ("10", "20", "40"),
        )
        self.assertEqual({k: v for k, v in awards.items() if v}, {"bench_rotation_40": 80})

    def test_team_roster_brings_its_split_size_along(self):
        import raid_team as team
        import raid_types

        rows = self.rows(45, n1_40="yes")
        result, request = self.build(rows, [("n1_40", 9000)], split=20)
        doc = team.build_proposal(RosterEditor(result, request), "Ana")
        self.assertEqual(doc["onyxia_split"], 20)
        self.assertEqual(doc["events"]["n1_40"]["start"], 9000)
        whole, whole_request = self.build(rows, [("n1_40", 9000)])
        fitted = team.with_onyxia(whole, whole_request, doc)
        self.assertEqual(raid_types.onyxia_split(fitted[1]["config"]), 20)
        self.assertIsNone(raid_types.onyxia_split(whole_request["config"]))
        editor = RosterEditor(*fitted)
        report = team.import_proposal(editor, doc, "x.json")
        self.assertEqual((report["placed"], report["notes"]), (40, []))
        for bad in (3, "20", True):
            with self.assertRaisesRegex(team.TeamError, "split size"):
                team.validate_proposal(dict(doc, onyxia_split=bad))

    def test_parse_night_can_target_onyxia_splits(self):
        import raid_parse

        c = config()
        c["parse_night"] = dict(
            enabled=True, night="n1", raid_type="40", metric="median", weight=100
        )
        self.assertTrue(raid_parse.settings(c))
        import raid_types

        self.assertTrue(raid_parse.settings(raid_types.with_onyxia(c, 20)))

    def test_setup_splits_controls(self):
        try:
            import tkinter as tk

            from raid_gui import RaidApp
        except ImportError as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"No graphical display: {e}")
        try:
            app = RaidApp(root)
            app.event_text.delete("1.0", "end")
            app.event_text.insert("1.0", "123456789012345678")
            self.assertFalse(app.onyxia_splits.get())
            self.assertEqual(str(app.onyxia_raiders_entry["state"]), "disabled")
            self.assertEqual(app.request()["config"]["raids"]["40"]["size"], 40)
            self.assertEqual(app.onyxia_raiders.get(), "30")
            app.onyxia_splits.set(True)
            self.assertEqual(str(app.onyxia_raiders_entry["state"]), "normal")
            app.onyxia_raiders.set("25")
            rules = app.request()["config"]["raids"]["40"]
            self.assertEqual((rules["size"], rules["min_tanks"], rules["min_healers"]), (25, 2, 4))
            app.onyxia_raiders.set("4")
            with self.assertRaisesRegex(ValueError, "Onyxia splits"):
                app.request()
            app.onyxia_splits.set(False)
            self.assertEqual(app.request()["config"]["raids"]["40"]["size"], 40)
            self.assertEqual(app.cfg["raids"]["40"]["size"], 40)
        finally:
            root.destroy()


class RaidLeads(unittest.TestCase):
    """A raid lead in every raid: profile flag, schedule, editor."""

    solve_events = Onyxia.solve_events
    event = Onyxia.event

    def uid(self, i):
        return str(10**17 + i)

    def leads_in(self, result):
        return [
            sum(m["raid_lead"] for m in r["members"])
            for r in result["rosters"]
            if not r["cancelled"]
        ]

    def test_profile_flag_is_saved_and_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.json"
            store = ProfileStore(path)
            record = dict(
                row(1, "dps", "mage", "fire"), player=self.uid(1), profile_id_stable="yes"
            )
            store.observe([record], "raid-helper", config()["nights"], config()["raids"])
            fields = dict(label="", notes="", confirmed={})
            self.assertEqual(store.raid_lead_ids("raid-helper"), [])
            store.update("raid-helper", self.uid(1), **fields, raid_lead=True)
            store.update("raid-helper", self.uid(1), **fields)  # other edits keep it
            self.assertEqual(ProfileStore(path).raid_lead_ids("raid-helper"), [self.uid(1)])
            with self.assertRaisesRegex(ValueError, "raid lead"):
                store.update("raid-helper", self.uid(1), **fields, raid_lead="yes")
            doc = json.loads(path.read_text())
            doc["profiles"]["raid-helper"][self.uid(1)]["raid_lead"] = "yes"
            path.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, "raid lead"):
                ProfileStore(path)
            # Profiles from before the flag existed still load.
            del doc["profiles"]["raid-helper"][self.uid(1)]["raid_lead"]
            path.write_text(json.dumps(doc))
            self.assertEqual(ProfileStore(path).raid_lead_ids("raid-helper"), [])

    def test_leads_are_spread_over_the_raids(self):
        events = [self.event(1, "Barrow Deeps 10 Man", "22-12-2026", 34, tanks=6)]
        leads = [self.uid(i) for i in (30, 31, 32)]  # three interchangeable mages
        result, request = self.solve_events(events, raid_lead_ids=leads)
        self.assertEqual(self.leads_in(result), [1, 1, 1])
        editor = RosterEditor(result, request)
        self.assertEqual(editor.current["points"]["raid_lead"], 15000)
        self.assertAlmostEqual(editor.current["score"], result["stats"][-1]["score"], delta=1)

    def test_a_lead_beats_signup_priority(self):
        # Unused, the feature changes nothing and says nothing.
        result, _ = self.solve_events([self.event(1, "Hyjal 20 Man", "22-12-2026", 40)])
        self.assertEqual(self.leads_in(result), [0])
        self.assertFalse(result["raid_leads_in_use"])
        # The only lead is tentative (worth 0 instead of 1,500 points) and still gets in.
        late = self.event(1, "Hyjal 20 Man", "22-12-2026", 40, tanks=3)
        late["signUps"][-1]["className"] = "Tentative"
        result, _ = self.solve_events([late], raid_lead_ids=[late["signUps"][-1]["userId"]])
        self.assertEqual(self.leads_in(result), [1])
        # Without any lead among the signups every raid still runs, with a notice.
        barrow = self.event(1, "Barrow Deeps 10 Man", "22-12-2026", 34, tanks=6)
        result, request = self.solve_events([barrow], raid_lead_ids=["9" * 18])
        self.assertEqual(self.leads_in(result), [0, 0, 0])
        warnings = RosterEditor(result, request).current["warnings"]
        self.assertEqual(sum("no raid lead" in w for w in warnings), 3)
        from raid_reporting import lead_text, readable_report

        self.assertEqual(readable_report(result).count(": no raid lead"), 3)
        self.assertEqual(lead_text(result, result["rosters"][0]), "No raid lead")

    def edited(self):
        events = [self.event(1, "Barrow Deeps 10 Man", "22-12-2026", 24, tanks=4)]
        leads = [self.uid(i) for i in (20, 21)]
        editor = RosterEditor(*self.solve_events(events, raid_lead_ids=leads))
        where = {p: k for k, ms in editor.layout.items() for p, _ in ms if p in leads}
        self.assertEqual(len({k[1] for k in where.values()}), 2)
        return editor, leads, where

    def test_moving_the_last_lead_out_needs_approval(self):
        from raid_editor import RaidLeadRemoved

        editor, (a, b), where = self.edited()
        bench = ("n1", None, None)
        before = deepcopy(editor.layout)
        # Swapping the only lead with a benched player.
        spare = next(
            p for p in editor.bench("n1") if editor.by_id[p].role == "dps" and p not in (a, b)
        )
        with self.assertRaisesRegex(RaidLeadRemoved, "Tuesday / Barrow Deeps") as caught:
            editor.move(a, where[a], bench, spare)
        self.assertEqual(len(caught.exception.raids), 1)
        self.assertEqual(editor.layout, before)
        # Swapping one lead for the other leaves both raids with one.
        editor.move(a, where[a], where[b], b)
        self.assertEqual(len(editor.with_lead(editor.layout)), 2)
        editor.undo()
        # Another party of the same raid is not leaving it.
        n, rid, g = where[a]
        other = (n, rid, 1 - g)
        swap = next(p for p, r in editor.layout[other] if r == "dps")
        editor.move(a, where[a], other, swap)
        editor.undo()
        editor.move(a, where[a], bench, spare, allow_no_lead=True)
        self.assertEqual(len(editor.with_lead(editor.layout)), 1)
        self.assertEqual(sum("no raid lead" in w for w in editor.current["warnings"]), 1)
        # The raid has none now, so further moves there do not ask again.
        editor.move(a, bench, where[a], spare)
        self.assertEqual(editor.layout.keys(), before.keys())
        self.assertEqual(len(editor.with_lead(editor.layout)), 2)
        applied = editor.result()
        self.assertEqual(sorted(applied["planning_raid_lead_ids"]), sorted([a, b]))
        self.assertTrue(applied["raid_leads_in_use"])

    def test_the_window_asks_before_the_move(self):
        try:
            from raid_editor_ui import move_with_confirmation
        except ImportError as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        editor, (a, _), where = self.edited()
        bench = ("n1", None, None)
        before = deepcopy(editor.layout)
        spare = next(p for p in editor.bench("n1") if editor.by_id[p].role == "dps")
        with mock.patch("raid_editor_ui.messagebox.askyesno", return_value=False) as ask:
            self.assertFalse(move_with_confirmation(editor, (where[a], a), (bench, spare), None))
            self.assertEqual(editor.layout, before)
            self.assertIn("raid lead", ask.call_args.args[1])
            ask.return_value = True
            self.assertTrue(move_with_confirmation(editor, (where[a], a), (bench, spare), None))
        self.assertEqual(len(editor.with_lead(editor.layout)), 1)


class AutomaticRaidLeads(unittest.TestCase):
    """Whoever posted a signup, or is named in it as a leader, is a raid lead."""

    solve_events = Onyxia.solve_events
    event = Onyxia.event
    ana, ben, will = "1" * 18, "2" * 18, "3" * 18

    def uid(self, i):
        return str(10**17 + i)

    def test_leaders_named_in_the_text(self):
        from raid_leads import Names, named_leaders

        ana, ben, will, other = self.ana, self.ben, self.will, "9" * 18
        names = Names(
            [(ana, "Ana"), (ben, "Ben / Benny"), (will, "Will"), ("4" * 18, "Cy"), ("5" * 18, "Cy")]
        )
        for text, expected in (
            ("**Raid Leader:** Ana", [ana]),
            ("RL: Ana, Ben (tank) and Will", [ana, ben, will]),
            ("Raid lead Ana will organise, Ben brings flasks", [ana]),
            ("The raid lead will post loot", []),
            (f"Led by <@!{other}> & Will", [other, will]),
            ("Raid leaders:\n- Ana\n- Ben\nWill brings flasks\nBring food", [ana, ben, will]),
            ("Raid leaders:\n- Ana\nBring flasks\nBen", [ana]),
            ("\U0001f525 Raid Lead \U0001f525 Ana", [ana]),
            ("Tank lead: Ana\nLoot lead: Ben\nLead healer: Will", []),
            ("Leader: Cy", []),  # two people have that name
            ("Ana (RL)", [ana]),
            ("Ben is leading, Ana tanks", [ben]),
            ("Hyjal 20 Man with Ana", []),
            ("Anabel leads: bring food", []),
        ):
            self.assertEqual(named_leaders(text, names), expected, text)

    def test_poster_and_co_leaders_in_any_shape(self):
        from raid_leads import leaders_of

        people = [(self.ana, "Ana"), (self.ben, "Ben")]
        posted = [dict(id=self.ana, why="posted")]
        for event in (
            dict(leaderId=self.ana, leaderName="Someone"),
            dict(leaderId=int(self.ana)),
            dict(leaderName="Ana"),
            dict(creator=self.ana),
            dict(creator=dict(id=self.ana, name="x")),
        ):
            self.assertEqual(leaders_of(event, people), posted, event)
        for co in (self.ben, [self.ben], [dict(id=self.ben)], "Ben", ["Ben"], f"<@{self.ben}>"):
            self.assertEqual(
                leaders_of(dict(leaderId=self.ana, coLeaders=co, description="RL: Ana"), people),
                [*posted, dict(id=self.ben, why="named")],
            )
        self.assertEqual(leaders_of(dict(title="Hyjal", coLeaders=None), people), [])

    def test_first_build_already_uses_them(self):
        event = self.event(1, "Barrow Deeps 10 Man", "22-12-2026", 34, tanks=6)
        event["leaderId"] = self.uid(30)
        event["description"] = f"Raid leads: <@{self.uid(31)}>, {event['signUps'][-2]['name']}"
        result, _ = self.solve_events([event])
        self.assertEqual(
            result["planning_raid_lead_ids"],
            sorted([self.uid(30), self.uid(31), event["signUps"][-2]["userId"]]),
        )
        self.assertEqual(
            [
                sum(m["raid_lead"] for m in r["members"])
                for r in result["rosters"]
                if not r["cancelled"]
            ],
            [1, 1, 1],
        )
        self.assertIn("posted it", " ".join(result["summary"]))
        # An officer's "no" wins.
        result, _ = self.solve_events([event], not_raid_lead_ids=[self.uid(30)])
        self.assertNotIn(self.uid(30), result["planning_raid_lead_ids"])

    def test_shared_signups_keep_the_leaders(self):
        from raid_leads import detected
        from raid_team import event_summary

        source = dict(event_id="1", title="Hyjal", leaders=[dict(id=self.ana, why="posted")])
        for sources in ({"n1_20": source}, event_summary({"n1_20": source})):
            self.assertEqual(detected(sources), {self.ana: 'Posted the signup "Hyjal"'})
        self.assertNotIn("leaders", event_summary({"n1_20": dict(event_id="1")})["n1_20"])

    def test_an_officers_choice_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.json"
            store = ProfileStore(path)
            rows = [
                dict(row(i, "dps", "mage", "fire"), player=self.uid(i), profile_id_stable="yes")
                for i in (1, 2)
            ]
            store.observe(rows, "raid-helper", config()["nights"], config()["raids"])
            one, two, unknown = self.uid(1), self.uid(2), self.uid(3)
            why = {one: "Posted", two: "Named", unknown: "Posted"}
            self.assertEqual(store.mark_raid_leads("raid-helper", why), [one, two])
            self.assertEqual(store.mark_raid_leads("raid-helper", why), [])
            fields = dict(label="", notes="", confirmed={})
            store.update("raid-helper", one, **fields, raid_lead=False)
            store.update("raid-helper", two, **fields, raid_lead=True)  # saved without a change
            store = ProfileStore(path)
            self.assertEqual(store.not_raid_lead_ids("raid-helper"), [one])
            self.assertEqual(store.mark_raid_leads("raid-helper", why), [])
            self.assertEqual(store.raid_lead_ids("raid-helper"), [two])
            self.assertEqual(store.data["raid-helper"][two]["raid_lead_reason"], "Named")
            store.update("raid-helper", one, **fields, raid_lead=True)
            self.assertEqual(store.not_raid_lead_ids("raid-helper"), [])

    def test_app_ticks_the_profiles_after_a_build(self):
        try:
            import tkinter as tk

            from player_profiles_ui import ProfilesDialog
            from raid_gui import RaidApp

            root = tk.Tk()
        except (ImportError, tk.TclError) as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            event = self.event(1, "Hyjal 20 Man", "22-12-2026", 24, tanks=3)
            event["leaderId"] = self.uid(20)
            result, request = self.solve_events([event])
            app = RaidApp(root)
            with tempfile.TemporaryDirectory() as tmp:
                app.profile_store = ProfileStore(Path(tmp) / "p.json")
                app.install_result(result, request)
                self.assertEqual(app.profile_store.raid_lead_ids("raid-helper"), [self.uid(20)])
                self.assertIn("New raid leads", app.status.get())
                # The finished schedule still counts as built with the current profiles.
                self.assertEqual(
                    request["raid_lead_ids"], app.profile_store.raid_lead_ids("raid-helper")
                )
                app.install_result(result, request, "again")
                self.assertEqual(app.status.get(), "again")
                dialog = ProfilesDialog(app)
                dialog.refresh(("raid-helper", self.uid(20)))
                root.update()
                self.assertIn("Ticked automatically: posted", dialog.lead_text.get())
                dialog.raid_lead.set(False)
                dialog.save()
                self.assertEqual(app.profile_store.not_raid_lead_ids("raid-helper"), [self.uid(20)])
                self.assertNotIn("automatically", dialog.lead_text.get())
                dialog.close()
        finally:
            root.destroy()


class EveryEditIsPossible(unittest.TestCase):
    """The editor warns about a broken rule, but never refuses the change."""

    def make(self, second_sunday=False, **request):
        # Tuesday: players 0-9 in a full Barrow Deeps, 10-15 benched.
        # Sunday: 14 and 20-28 (and 30-39 in a second group with second_sunday).
        base = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] + [("dps", "mage", "fire")] * 6
        extra = [
            ("tank", "paladin", "protection"),
            ("tank", "warrior", "protection"),
            ("healer", "druid", "restoration"),
            ("healer", "paladin", "holy"),
            ("dps", "mage", "fire"),
            ("dps", "rogue", "combat"),
        ]
        rows = [row(i, *who, n1_10="yes") for i, who in enumerate(base)]
        rows += [row(10 + i, *who, n1_10="yes") for i, who in enumerate(extra)]
        rows[14]["n2_10"] = "yes"
        sunday = [*range(20, 29), 14]
        rows += [row(20 + i, *who, n2_10="yes") for i, who in enumerate(base[:9])]
        groups = [("n1", 1, range(10)), ("n2", 1, sunday)]
        if second_sunday:
            rows += [row(30 + i, *who, n2_10="yes") for i, who in enumerate(base)]
            groups.append(("n2", 2, range(30, 40)))
        roles = {r["player"]: r["role"] for r in rows}
        for r in rows:
            r["profile_id_stable"] = "yes"
        rosters = []
        for n, number, ids in groups:
            members = [dict(player_id=str(i), role=roles[str(i)]) for i in ids]
            parties = [
                dict(number=1, members=members[:5]),
                dict(number=2, members=members[5:]),
            ]
            rosters.append(
                dict(
                    night_key=n,
                    raid_type="10",
                    run=number,
                    size=10,
                    cancelled=False,
                    groups=parties,
                )
            )
        sources = {
            "n1_10": dict(event_id="1", title="Barrow", date="2026-12-22"),
            "n2_10": dict(event_id="2", title="Barrow", date="2026-12-27"),
        }
        result = dict(rosters=rosters, planning_rows=rows, event_sources=sources)
        request = dict(config=config(), cross_role=True, **request)
        return RosterEditor(result, request), request

    tue, tue2, sun = ("n1", "10", 0), ("n1", "10", 1), ("n2", "10", 0)
    bench, sunday_bench = ("n1", None, None), ("n2", None, None)

    def warned(self, editor, text, change, *args, **approvals):
        """The change warns once, leaves the roster alone, and then goes through."""
        from raid_editor import RuleBroken

        before = deepcopy(editor.layout)
        with self.assertRaisesRegex(RuleBroken, text):
            change(*args, **approvals)
        self.assertEqual(editor.layout, before)
        change(*args, **approvals, allow_rule_break=True)
        self.assertNotEqual(editor.layout, before)
        self.assertRegex(" ".join(editor.current["warnings"]), text)

    def test_attendance_accepts_both_seats(self):
        from raid_attendance import export_snapshot

        ed, _ = self.make()
        ed.move("14", self.bench, self.tue, "4", keep_conflicts=True)
        result = ed.result(allow_problems=True)
        # Attendance only tracks real Discord IDs.
        import re

        text = re.sub(
            r'"player(_id)?": "(\d+)"', r'"player\1": "1000000000000000\2"', json.dumps(result)
        )
        _, saved = export_snapshot(json.loads(text))
        self.assertEqual(
            [len(r["attendee_ids"]) for r in saved["raids"] if not r["cancelled"]], [10, 10]
        )

    def test_moves_are_logged_with_their_score_change(self):
        ed, _ = self.make()
        self.assertEqual(ed.log, [])
        start = ed.current["score"]
        ed.move("4", self.tue, self.bench)
        ed.move("15", self.bench, self.tue)
        ed.move("0", self.tue, self.tue2, "5")
        ed.change_role("2", self.tue, "dps")
        ed.move("20", self.sun, self.sunday_bench)
        ed.move("14", self.bench, self.tue2, "6")
        self.assertEqual(
            [note for note, *_ in ed.log],
            [
                "P4: Tue Barrow 1 → bench",
                "P15: bench → Tue Barrow 1",
                "P0 (party 1) ↔ P5 (party 2) in Tue Barrow 1",
                "P2: healer → dps in Tue Barrow 1",
                "P20: Sun Barrow 1 → bench",
                "P14 (bench) ↔ P6 (Tue Barrow 1); P14 left Sun Barrow 1",
            ],
        )
        self.assertEqual(start + sum(change for _, change, _ in ed.log), ed.current["score"])
        ed.undo()
        self.assertEqual(len(ed.log), 5)
        ed.reset()
        self.assertEqual(ed.log[-1][0], "Reset to the starting roster")
        self.assertEqual(sum(change for _, change, _ in ed.log), 0)

    def test_swaps_explain_their_score_change(self):
        ed, _ = self.make()
        # Two mages who are both signed up: only what really differs is mentioned.
        ed.by_id["15"].raid_lead = True
        ed.move("15", self.bench, self.tue, "4")
        _, change, reasons = ed.log[-1]
        self.assertEqual(sum(points for points, _ in reasons), change)
        texts = [text for _, text in reasons]
        self.assertEqual(reasons[0], (5000, "raid lead gained"))
        self.assertFalse([t for t in texts if "signup" in t or "has a raid" in t], texts)
        # A tentative player for an available one: his signup is the reason.
        ed, _ = self.make()
        ed.by_id["15"].signup_states["n1", "10"] = "tentative"
        ed.move("15", self.bench, self.tue, "4")
        _, change, reasons = ed.log[-1]
        self.assertEqual(sum(points for points, _ in reasons), change)
        self.assertIn((-1500, "P4's available signup no longer counts"), reasons)
        # Every kind of swap adds up, whatever it involves.
        ed, _ = self.make()
        pairs = [
            ("10", self.bench, self.tue, "4"),
            ("12", self.bench, self.tue2, "5"),
            ("0", self.tue, self.tue2, "6"),
            ("20", self.sun, self.tue, "2"),
            ("21", self.sun, self.bench, "5"),
        ]
        for pid, source, target, other in pairs:
            ed.move(
                pid,
                source,
                target,
                other,
                allow_unsigned=True,
                allow_rule_break=True,
                resolve_conflicts=True,
            )
            _, change, reasons = ed.log[-1]
            self.assertEqual(sum(points for points, _ in reasons), change, reasons)
            self.assertTrue(all(points and text for points, text in reasons))
        # Plain moves and role changes keep their single line.
        ed.move(ed.layout[self.tue][0][0], self.tue, self.bench, allow_rule_break=True)
        self.assertEqual(ed.log[-1][2], [])

    def test_buff_reasons_name_the_buff(self):
        ed, _ = self.make()
        before, after = deepcopy(ed.current), deepcopy(ed.current)
        raid = ("n1", "10")
        before["causes"] = {
            ("buff_base", raid, "Fortitude"): (40, ""),
            ("group_buff_base", raid, ("Windfury", 0)): (30, ""),
        }
        after["causes"] = {
            ("buff_base", raid, "Intellect"): (25, ""),
            ("group_buff_base", raid, ("Windfury", 1)): (20, ""),
        }
        self.assertEqual(
            ed.explain(before, after),
            [
                (-40, "raid lost Fortitude"),
                (-30, "party 1 lost Windfury"),
                (25, "raid gained Intellect"),
                (20, "party 2 gained Windfury"),
            ],
        )

    def test_long_reasons_are_added_up(self):
        from raid_editor_ui import MoveList

        reasons = [(10 - i, f"r{i}") for i in range(9)]
        short = MoveList.shortened(mock.Mock(MAX_REASONS=6), reasons)
        self.assertEqual(len(short), 6)
        self.assertEqual(sum(p for p, _ in short), sum(p for p, _ in reasons))
        self.assertEqual(short[-1][1], "4 smaller changes")

    def test_move_list_grows_before_it_scrolls(self):
        try:
            import tkinter as tk

            from raid_editor_ui import MoveList

            root = tk.Tk()
        except (ImportError, tk.TclError) as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            root.geometry("260x700")
            moves = MoveList(root, width=25)
            moves.show([("Nothing changed", 0, [])])
            root.update()
            self.assertIn("No score changes", moves.text.get("1.0", "end"))
            heights = []
            for count in (1, 3, 60, 3):
                moves.show([(f"P{i}: bench → Tue Barrow 1", 10 - i * 20, []) for i in range(count)])
                root.update()
                heights.append(int(moves.text.cget("height")))
                self.assertEqual(moves.scrollbar.winfo_ismapped(), count == 60)
                self.assertEqual(moves.text.yview()[1], 1.0)
                if count != 60:
                    self.assertEqual(moves.text.yview()[0], 0.0)
            self.assertLess(heights[0], heights[1])
            self.assertEqual((heights[2], heights[3]), (MoveList.MAX_LINES, heights[1]))
        finally:
            root.destroy()

    def test_role_limits(self):
        ed, _ = self.make()
        limit = ed.instances["10"]["max_tanks"]
        moves = [("10", "4"), ("11", "5")]
        have = 2
        for tank, dps in moves:
            party = next(k for k, ms in ed.layout.items() if (dps, "dps") in ms)
            have += 1
            if have > limit:
                self.warned(ed, f"{have} tanks", ed.move, tank, self.bench, party, dps)
            else:
                ed.move(tank, self.bench, party, dps)
        self.assertGreater(have, limit)
        # Moving inside the raid does not make it worse, so nothing is asked again.
        ed.move("0", self.tue, self.tue2, "6")

    def test_raid_size_is_a_hard_limit(self):
        ed, _ = self.make()
        ed.instances["10"] = {**ed.instances["10"], "size": 8}
        for pid, party in (("4", self.tue), ("5", self.tue2)):
            ed.layout[party] = [m for m in ed.layout[party] if m[0] != pid]
        ed.layout[self.sun] = ed.layout[self.sun][:3]
        before = deepcopy(ed.layout)
        with self.assertRaisesRegex(ValueError, r"is full \(8 players\)"):
            ed.move("15", self.bench, self.tue, allow_rule_break=True)
        self.assertEqual(ed.layout, before)
        ed.move("15", self.bench, self.tue2, "6")  # a swap keeps the size
        ed.move("15", self.tue2, self.tue)  # so does changing parties
        self.assertEqual(len(ed.layout[self.tue]), 5)

    def test_unfinished_raids_do_not_lock_their_players(self):
        from raid_editor import LOCKED_BENCH_GROUP

        ed, _ = self.make()
        ed.by_id["4"].avail.add(("n1", "20"))
        ed.by_id["4"].profiles["n1", "20"] = ("mage", "fire", "dps")
        self.assertEqual(dict(ed.bench_groups("n1"))[LOCKED_BENCH_GROUP], ["14"])
        self.assertNotIn("4", ed.bench("n1"))
        # A complete raid locks; with one seat open it no longer does.
        ed.move("20", self.sun, self.sunday_bench)
        groups = dict(ed.bench_groups("n1"))
        self.assertNotIn(LOCKED_BENCH_GROUP, groups)
        self.assertIn("14", groups["10-man only"])
        self.assertIn("In unfinished Sunday", ed.bench_lockout_text("14", "n1"))
        self.assertNotIn("14", ed.bench("n2"))  # still seated in that raid
        # Placing him asks nothing and takes him out of the unfinished raid.
        ed.move("14", self.bench, self.tue, "4")
        self.assertEqual(ed.seats()["14"], [("n1", "10")])
        self.assertEqual(ed.dropped, ["P14 left Sunday / Barrow Deeps (10) - Raid 1"])
        ed.move("20", self.sunday_bench, self.sun)
        self.assertEqual(ed.dropped, [])
        ed.undo()
        ed.undo()  # brings both seats back in one step
        self.assertEqual(ed.seats()["14"], [("n2", "10")])
        # Same night: a seat in an unfinished raid leaves the other raid open.
        self.assertNotIn("4", ed.bench("n1"))
        ed.move("0", self.tue, self.bench)
        self.assertIn("4", dict(ed.bench_groups("n1"))["20-man only"])

    def test_leaving_an_unfinished_raid_never_asks(self):
        # Neither the last raid lead, nor the last player, nor an earlier group matters.
        ed, _ = self.make(second_sunday=True)
        ed.by_id["14"].raid_lead = True
        for party in (self.sun, ("n2", "10", 1)):
            for pid, _ in list(ed.layout[party]):
                if pid != "14":
                    ed.move(pid, party, self.sunday_bench, allow_rule_break=True)
        with (
            mock.patch("raid_editor_ui.messagebox.askyesno") as two,
            mock.patch("raid_editor_ui.messagebox.askyesnocancel") as three,
        ):
            from raid_editor_ui import move_with_confirmation, moved_text

            args = (ed, (self.bench, "14"), (self.tue, "4"), None)
            self.assertTrue(move_with_confirmation(*args))
            two.assert_not_called()
            three.assert_not_called()
        self.assertEqual(ed.seats()["14"], [("n1", "10")])
        self.assertIn("P14 left Sunday", moved_text(ed.dropped))

    def test_missing_role_also_counts_as_unfinished(self):
        ed, _ = self.make()
        self.assertIn(("n2", "10"), ed.complete_raids(ed.layout))
        ed.change_role("21", self.sun, "dps")
        self.assertNotIn(("n2", "10"), ed.complete_raids(ed.layout))
        self.assertIn("14", dict(ed.bench_groups("n1"))["10-man only"])

    def test_any_role_of_the_class(self):
        ed, _ = self.make()
        self.assertEqual(ed.roles("2", self.tue), ["healer", "dps"])
        self.assertEqual(ed.roles("3", self.tue), ["healer", "dps"])
        self.assertEqual(set(ed.roles("1", self.tue)), {"tank", "healer", "dps"})
        self.assertEqual(ed.roles("4", self.tue), ["dps"])
        self.warned(ed, "not a signed or confirmed role", ed.change_role, "1", self.tue, "healer")
        self.assertEqual(ed.profile("1", self.tue).spec_for_role("healer"), "restoration")
        # The chosen role stays when only the party changes, and survives Apply.
        ed.move("1", self.tue, self.tue2, "5")
        self.assertIn(("1", "healer"), ed.layout[self.tue2])
        again = RosterEditor(ed.result(allow_problems=True), ed.request)
        self.assertIn(("1", "healer"), again.layout[self.tue2])
        with self.assertRaisesRegex(ValueError, "no tank spec"):
            ed.change_role("4", self.tue, "tank")

    def test_emptying_raids_and_breaking_the_order(self):
        ed, _ = self.make(second_sunday=True)
        self.warned(ed, "Earlier 10-man", ed.move, "20", self.sun, self.sunday_bench)
        ed.move("21", self.sun, self.sunday_bench)  # still broken, not asked again
        for party in (self.tue, self.tue2):
            for pid, _ in list(ed.layout[party]):
                if sum(len(ed.layout[p]) for p in (self.tue, self.tue2)) > 1:
                    ed.move(pid, party, self.bench)
        last = ed.layout[self.tue2][0][0]
        self.warned(ed, "nobody is left", ed.move, last, self.tue2, self.bench)

    def test_benches_of_other_nights(self):
        ed, _ = self.make()
        ed.move("4", self.tue, self.bench)
        ed.move("5", self.tue2, self.sunday_bench)
        self.assertIn("5", ed.bench("n1"))
        ed.move("24", self.sun, self.sunday_bench)
        # Tuesday's bench onto Sunday's raid: not signed up, so it asks and then moves.
        with self.assertRaisesRegex(ValueError, "did not sign up"):
            ed.move("15", self.bench, self.sun)
        ed.move("15", self.bench, self.sun, allow_unsigned=True)
        self.assertIn(("15", "dps"), ed.layout[self.sun])

    def test_keeping_both_seats(self):
        from raid_editor_ui import move_with_confirmation

        ed, _ = self.make()
        args = (ed, (self.bench, "14"), (self.tue, "4"), None)
        with (
            mock.patch("raid_editor_ui.messagebox.askyesnocancel", return_value=False) as three,
            mock.patch("raid_editor_ui.messagebox.askyesno") as two,
        ):
            self.assertTrue(move_with_confirmation(*args))
            three.assert_called_once()
            self.assertEqual(ed.seats()["14"], [("n1", "10"), ("n2", "10")])
            self.assertRegex(" ".join(ed.current["warnings"]), "one of these is allowed per")
            # The approved double seat is not questioned again.
            self.assertTrue(move_with_confirmation(ed, (self.tue, "14"), (self.tue2, "5"), None))
            three.assert_called_once()
            two.assert_not_called()
        # The same raid twice cannot be kept.
        with self.assertRaisesRegex(ValueError, "already in this party|conflicts"):
            ed.move("14", self.tue2, ("n2", "10", 1), "25", keep_conflicts=True)

    def test_unfinished_roster_can_be_applied_and_reopened(self):
        from raid_attendance import export_snapshot
        from raid_discord import messages, render_all_rosters
        from raid_reporting import readable_report

        ed, request = self.make()
        ed.move("14", self.bench, self.tue, "4", keep_conflicts=True)
        for pid, party in (("20", self.sun), ("21", self.sun)):
            ed.move(pid, party, self.sunday_bench)
        problems = " ".join(ed.apply_problems())
        self.assertIn("8/10 seats, missing 2 tank", problems)
        with self.assertRaisesRegex(ValueError, "Incomplete roster"):
            ed.result()
        for empty in (False, True):
            if empty:
                for party in (self.sun, ("n2", "10", 1)):
                    for pid, _ in list(ed.layout[party]):
                        ed.move(pid, party, self.sunday_bench, allow_rule_break=True)
            result = ed.result(allow_problems=True)
            json.dumps(result)
            self.assertIn("NEEDS ATTENTION", readable_report(result))
            raids = [r for r in result["rosters"] if not r["cancelled"]]
            self.assertEqual([len(r["members"]) for r in raids], [10, 0 if empty else 8])
            render_all_rosters(raids)
            for raid in raids:
                messages(result, raid)
            _, saved = export_snapshot(result)
            self.assertEqual(
                [r["night_key"] for r in saved["raids"] if not r["cancelled"]],
                ["n1"] if empty else ["n1", "n2"],
            )
            again = RosterEditor(result, request)
            self.assertEqual(
                {k: sorted(v) for k, v in again.layout.items()},
                {k: sorted(v) for k, v in ed.layout.items()},
            )

    def test_shared_roster_keeps_the_broken_rules(self):
        import raid_team as team

        ed, _ = self.make()
        ed.move("14", self.bench, self.tue, "4", keep_conflicts=True)
        ed.change_role("1", self.tue, "healer", allow_rule_break=True)
        doc = json.loads(json.dumps(team.build_proposal(ed, "Ana")))
        self.assertTrue(doc["rules_overridden"])
        self.assertFalse(doc["complete"])
        other, _ = self.make()
        report = team.import_proposal(other, doc)
        self.assertEqual((report["placed"], report["notes"]), (20, []))
        self.assertEqual(
            {k: sorted(v) for k, v in other.layout.items()},
            {k: sorted(v) for k, v in ed.layout.items()},
        )

    def test_apply_asks_about_problems(self):
        from raid_editor_ui import RosterEditorDialog

        dialog = mock.Mock(base=None)
        dialog.editor, _ = self.make()
        dialog.editor.move("4", self.tue, self.bench)
        original = dialog.app.result
        with mock.patch("raid_editor_ui.messagebox.askyesno", return_value=False) as ask:
            RosterEditorDialog.apply(dialog)
            self.assertIn("9/10 seats", ask.call_args.args[1])
            self.assertIs(dialog.app.result, original)
            ask.return_value = True
            RosterEditorDialog.apply(dialog)
        self.assertTrue(dialog.app.result["manual_edit"])


class RaidWideRelationships(unittest.TestCase):
    """Preferences are about sharing a raid. The party inside the raid never matters."""

    solve_events = Onyxia.solve_events
    event = Onyxia.event

    def uid(self, i):
        return str(10**17 + i)

    def raid_of(self, result, uid):
        return next(
            (r["name"] for r in result["rosters"] for m in r["members"] if m["player_id"] == uid),
            None,
        )

    def test_party_inside_the_raid_does_not_count(self):
        a, b = self.uid(20), self.uid(21)
        event = self.event(1, "Hyjal 20 Man", "22-12-2026", 20, tanks=3)
        event["signUps"][-1]["userId"], event["signUps"][-2]["userId"] = a, b
        for kind, score in (("friend", 1), ("avoid", -1)):
            pairs = [dict(a=a, b=b, kind=kind)]
            result, request = self.solve_events([event], relationship_pairs=pairs)
            editor = RosterEditor(result, request)
            seen = set()
            parties = sorted(editor.layout)
            for target in parties:
                here = next(k for k, ms in editor.layout.items() if (a, "dps") in ms)
                if here != target:
                    other = next(p for p, _ in editor.layout[target] if p != b)
                    editor.move(a, here, target, other)
                together = any({a, b} <= {p for p, _ in ms} for ms in editor.layout.values())
                summary = editor.current["raw"]["relationship_summary"]
                self.assertEqual(summary["score"], score)
                self.assertEqual(summary["details"][0]["shared"], 1)
                seen.add(together)
            self.assertEqual(seen, {True, False})

    def test_schedule_splits_or_joins_whole_raids(self):
        event = self.event(1, "Barrow Deeps 10 Man", "22-12-2026", 20, tanks=4)
        plain, _ = self.solve_events([event])
        dps = [
            [m["player_id"] for m in r["members"] if m["role"] == "dps"]
            for r in plain["rosters"]
            if not r["cancelled"]
        ]
        self.assertEqual(len(dps), 2)
        apart = [dict(a=min(dps[0][:2]), b=max(dps[0][:2]), kind="avoid")]
        across = sorted([dps[0][2], dps[1][2]])
        result, _ = self.solve_events(
            [event],
            relationship_pairs=[*apart, dict(a=across[0], b=across[1], kind="friend")],
        )
        self.assertNotEqual(
            self.raid_of(result, apart[0]["a"]), self.raid_of(result, apart[0]["b"])
        )
        self.assertEqual(self.raid_of(result, across[0]), self.raid_of(result, across[1]))
        self.assertEqual(result["relationship_summary"]["score"], 1)


class MissingPeople(unittest.TestCase):
    """The all-raids image lists who was left out and who did not sign up."""

    solve_events = Onyxia.solve_events
    event = Onyxia.event

    def uid(self, i):
        return str(10**17 + i)

    def profile(self, name, status="ok", label="", raid="10"):
        target = dict(character=name, raid_type=raid, role="dps", spec="fire")
        score = dict(status=status) if status else None
        return dict(
            last_name=name,
            label=label,
            wcl_records=[dict(target={**target, "class": "mage"}, score=score)],
        )

    def result(self):
        event = self.event(1, "Hyjal 20 Man", "22-12-2026", 24, tanks=3)
        event["signUps"][-1]["className"] = "Tentative"
        event["signUps"].append(dict(event["signUps"][-1], userId="8" * 18, name="Gone"))
        event["signUps"][-1]["className"] = "Absence"
        return self.solve_events([event])

    def test_lists(self):
        from raid_discord import left_out

        result, _ = self.result()
        seated = {m["player_id"] for r in result["rosters"] for m in r["members"]}
        self.assertEqual(len(seated), 20)
        benched = [i for i in range(24) if self.uid(i) not in seated]
        profiles = {
            next(iter(seated)): self.profile("Rostered"),
            self.uid(benched[0]): self.profile("Benched"),
            "8" * 18: self.profile("Gone"),
            "7" * 18: self.profile("zed", label="Alice"),
            "6" * 18: self.profile("Ony", raid="40"),
            "5" * 18: self.profile("NoLogs", status="no_logs"),
            "4" * 18: self.profile("Linked", status=None),
            "3" * 18: dict(last_name="NoParse", label="", wcl_records=[]),
        }
        unrostered, missing = left_out(result, profiles)
        self.assertEqual(
            {p["name"] for p in unrostered},
            {p["name"] for p in result["players"] if p["signups"] and p["player_id"] not in seated},
        )
        self.assertEqual(len(unrostered), 4)
        self.assertEqual({p["detail"] for p in unrostered}, {"Tue Hyjal"})
        self.assertIn("Tentative", {p["tag"] for p in unrostered})
        self.assertEqual(
            [(p["name"], p["tag"], p["detail"]) for p in missing],
            [
                ("Alice", "", "Mage / Fire"),
                ("Ony", "", "Mage / Fire"),
            ],
        )
        self.assertEqual(left_out(result, {})[1], [])
        # "Gone" marked absent, which counts as an answer in either list.
        self.assertIn("8" * 18, {r["player"] for r in result["planning_rows"]})
        self.assertNotIn("Gone", {p["name"] for p in unrostered})

    def test_people_who_answered_unusably_and_pugs_are_not_listed(self):
        from raid_discord import left_out

        result, _ = self.result()
        first = next(p for p in result["players"] if p["signups"])
        pug = dict(first, player_id="gui-extra-1", name="Pug")
        silent = dict(first, player_id="2" * 18, name="Ignored", signups=[])
        result["players"] = [pug, silent]
        result["planning_rows"] = [
            dict(player="gui-extra-1", hypothetical="yes"),
            dict(player="2" * 18),
        ]
        self.assertEqual(left_out(result, {"2" * 18: self.profile("Ignored")}), ([], []))

    def test_image_and_window(self):
        from raid_discord import render_all_rosters

        result, request = self.result()
        raids = [r for r in result["rosters"] if not r["cancelled"]]
        person = dict(name="N" * 90, cls="mage", detail="x" * 200, tag="Tentative")
        plain = render_all_rosters(raids)
        both = render_all_rosters(raids, "", ([person] * 3, [person] * 41))
        self.assertGreater(both.size[0] * both.size[1], plain.size[0] * plain.size[1])
        self.assertEqual(render_all_rosters(raids, "", ([], [])).size, plain.size)
        try:
            import tkinter as tk

            from raid_discord_ui import DiscordExportDialog
            from raid_gui import RaidApp

            root = tk.Tk()
        except (ImportError, tk.TclError) as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            app = RaidApp(root)
            with tempfile.TemporaryDirectory() as tmp:
                app.profile_store = ProfileStore(Path(tmp) / "p.json")
                app.install_result(result, request)
                app.profile_store.data["raid-helper"]["7" * 18] = self.profile("Zed")
                # One raid, but there are people to show.
                export = DiscordExportDialog(app)
                self.assertEqual(export.combo.cget("values")[-1], "All raids · image only")
                export.step(9)
                self.assertGreater(export.full_image.size[1], 0)
                self.assertIn("not rostered: 4", export.status.get())
                self.assertIn("no signup: 1", export.status.get())
                export.window.destroy()
                app.profile_store = None
                DiscordExportDialog(app).window.destroy()
        finally:
            root.destroy()


class RelationshipsKeepBuffs(unittest.TestCase):
    """Playing together or apart never costs a raid an important buff for nothing."""

    def model_allows(self, before, after, buffs):
        """Whether the rule accepts going from one pair of raids to another."""
        from ortools.sat.python import cp_model

        m = cp_model.CpModel()
        by_slot = {}
        for slot in before:
            entries = []
            for p, role in {*before[slot], *after[slot]}:
                v = m.NewBoolVar(f"{slot}_{p.name}")
                m.Add(v == int((p, role) in after[slot]))
                entries.append((p, role, v))
            by_slot[slot] = entries
        rb.protect_important_buffs(m, by_slot, before, buffs)
        return cp_model.CpSolver().Solve(m) in (cp_model.OPTIMAL, cp_model.FEASIBLE)

    def test_rule(self):
        def who(i, cls):
            spec = {"hunter": "marksmanship", "warlock": "destruction"}.get(cls, "fire")
            c = config()
            rows = [row(i, "dps", cls, spec, n1_10="yes")]
            return rb.players_from_rows(rows, c["nights"], c["raids"])[0], "dps"

        hunter, mage, warlock, other = (
            who(0, "hunter"),
            who(1, "mage"),
            who(2, "warlock"),
            who(3, "mage"),
        )
        a, b = ("n1", "10"), ("n2", "10")

        def aura(weight, needs=1):
            return dict(
                name="Aura", weight=weight, providers=[{"class": "hunter"}], needs_count=needs
            )

        curse = dict(name="Curse", weight=1, providers=[{"class": "warlock"}])
        swap = ({a: [hunter], b: [mage]}, {a: [mage], b: [hunter]})
        # The other raid gets the buff it lacked.
        self.assertTrue(self.model_allows(*swap, [aura(3)]))
        # The other raid already had it, so nothing is gained.
        second = who(4, "hunter")
        loses = ({a: [hunter], b: [mage, second]}, {a: [mage], b: [hunter, second]})
        self.assertFalse(self.model_allows(*loses, [aura(3)]))
        self.assertFalse(self.model_allows(*loses, [aura(2)]))
        self.assertTrue(self.model_allows(*loses, [aura(1)]))  # not an important buff
        # Any buff counts as the gain, but it has to be in a different raid.
        self.assertFalse(
            self.model_allows(
                {a: [hunter], b: [other, second]},
                {a: [warlock], b: [other, second]},
                [aura(3), curse],
            )
        )
        self.assertTrue(
            self.model_allows(
                {a: [hunter], b: [other, second]},
                {a: [other], b: [warlock, second]},
                [aura(3), curse],
            )
        )
        # One gain does not pay for two losses.
        blessing = dict(name="Blessing", weight=3, providers=[{"class": "hunter"}])
        self.assertFalse(
            self.model_allows(
                {a: [hunter], b: [other, second]},
                {a: [other], b: [warlock, second]},
                [aura(3), blessing, curse],
            )
        )
        # Falling below the number of providers a buff needs is a loss too.
        self.assertFalse(
            self.model_allows(
                {a: [hunter, second], b: [mage]}, {a: [hunter, mage], b: [other]}, [aura(3, 2)]
            )
        )

    def test_schedule_keeps_the_buff(self):
        c = config()
        c["solver"].update(time_limit_seconds=6, num_workers=1, absolute_gap_points=0)
        # Worth so little that the 40-point allowance would not protect the buff.
        c["weights"]["buff_base"] = 1
        roles = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ] * 2
        roles += [("dps", "hunter", "marksmanship")] * 2 + [("dps", "mage", "fire")] * 10
        rows = [row(i, *who, n1_10="yes") for i, who in enumerate(roles)]
        pairs = [dict(a="8", b="9", kind="friend")]  # the only two hunters
        for weight, together in ((3, False), (1, True)):
            players = rb.players_from_rows(rows, c["nights"], c["raids"])
            buffs = [dict(name="Aura", weight=weight, providers=[{"class": "hunter"}])]
            result = rb.solve(players, c, buffs, [], pairs)
            raids = [{p.name for p, _ in ms} for ms in result["slots"].values() if ms]
            self.assertEqual(len(raids), 2)
            self.assertEqual(any({"8", "9"} <= r for r in raids), together, weight)


class OnyxiaWithEmptySeats(unittest.TestCase):
    """Onyxia may run with 35 to 40 players, and shows its empty seats."""

    solve_events = Onyxia.solve_events
    event = Onyxia.event

    def raid(self, count):
        result, request = self.solve_events([self.event(1, "Onyxia", "22-12-2026", count)])
        return result, request, next(r for r in result["rosters"] if r["raid_type"] == "40")

    def test_numbers(self):
        for count, seated in ((35, 35), (37, 37), (40, 40), (45, 40)):
            _, _, raid = self.raid(count)
            self.assertFalse(raid["cancelled"], count)
            self.assertEqual(len(raid["members"]), seated)
        _, _, raid = self.raid(34)
        self.assertTrue(raid["incomplete"])
        self.assertEqual(raid["seats_needed"], 1)

    def test_splits_and_other_raids_must_be_full(self):
        import raid_types
        import raid_viability as viability

        for rc in (raid_types.onyxia_rules(30), config()["raids"]["20"], config()["raids"]["10"]):
            self.assertEqual(viability.minimum_size(rc), rc["size"])
        self.assertEqual(config()["raids"]["40"], raid_types.onyxia_rules())
        result, _ = self.solve_events(
            [self.event(1, "Hyjal 20 Man", "22-12-2026", 19)],
        )
        self.assertTrue(result["rosters"][0]["cancelled"])

    def test_empty_seats_are_mentioned_and_shown(self):
        from raid_discord import render_roster_image
        from raid_reporting import empty_text, open_seats, readable_report

        result, request, raid = self.raid(35)
        self.assertEqual(empty_text(raid), "5 empty seats")
        self.assertEqual(sum(open_seats(raid).values()), 5)
        report = readable_report(result)
        self.assertIn("35/40 seats", report)
        self.assertIn("5 empty seats", report)
        # All eight parties are drawn, also when one of them is empty.
        full = self.raid(40)[2]
        self.assertEqual(render_roster_image(raid).size, render_roster_image(full).size)
        self.assertEqual(open_seats(full), {})
        # A split of 33 has 33 seats, not 35.
        odd = dict(size=33, members=[0] * 32, groups=[dict(number=1, members=[0] * 5)])
        self.assertEqual(sum(open_seats(odd).values()), 1)
        editor = RosterEditor(result, request)
        self.assertEqual(editor.apply_problems(), [])
        self.assertIn("can run with 35/40 players", " ".join(editor.current["warnings"]))
        self.assertAlmostEqual(editor.current["score"], result["stats"][-1]["score"], delta=1)
        party = next(k for k, ms in editor.layout.items() if any(r == "dps" for _, r in ms))
        pid = next(p for p, r in editor.layout[party] if r == "dps")
        editor.move(pid, party, (party[0], None, None))
        self.assertIn("34/40 seats", " ".join(editor.apply_problems()))

    def test_roster_page_lists_the_empty_seats(self):
        try:
            import tkinter as tk

            from raid_gui import RaidApp

            root = tk.Tk()
        except (ImportError, tk.TclError) as e:
            self.skipTest(f"Tkinter unavailable: {e}")
        try:
            result, request, raid = self.raid(36)
            app = RaidApp(root)
            app.profile_store = None
            app.install_result(result, request)
            app.raid_tree.selection_set(str(result["rosters"].index(raid)))
            app.show_raid()
            self.assertIn("4 empty seats", app.raid_desc.get())
            names = [app.party_tree.set(i, "Player") for i in app.party_tree.get_children()]
            self.assertEqual((len(names), names.count("EMPTY")), (40, 4))
        finally:
            root.destroy()


class TentativeFirstRaid(unittest.TestCase):
    """A seat on a tentative signup does not earn the first-raid bonus."""

    solve_events = Onyxia.solve_events
    event = Onyxia.event

    def uid(self, i):
        return str(10**17 + i)

    def test_tentative_seats_earn_no_first_raid_bonus(self):
        # Exactly ten people, two of them tentative: they fill the raid without a bonus.
        event = self.event(1, "Barrow Deeps 10 Man", "22-12-2026", 10, tanks=2)
        event["signUps"][4]["roleName"] = "DPS"
        for s in event["signUps"][-2:]:
            s["className"] = "Tentative"
        event["signUps"][4].update(className="Mage", specName="Fire")
        event["signUps"][5].update(className="Mage", specName="Fire", roleName="DPS")
        result, request = self.solve_events([event])
        self.assertEqual(len(result["rosters"][0]["members"]), 10)
        editor = RosterEditor(result, request)
        self.assertEqual(editor.current["points"]["everyone_placed"], 8000)
        self.assertAlmostEqual(editor.current["score"], result["stats"][-1]["score"], delta=1)

    def test_a_firm_signup_for_another_raid_still_counts(self):
        rows = [row(0, "dps", "mage", "fire", n1_10="yes", n2_20="yes")]
        c = config()
        player = rb.players_from_rows(rows, c["nights"], c["raids"])[0]
        player.signup_states["n1", "10"] = "tentative"
        self.assertFalse(player.earns_first_raid("n1", "10"))
        self.assertTrue(player.earns_first_raid("n2", "20"))

    def test_late_players_go_before_new_tentative_ones(self):
        """A late signup's second raid beats a tentative player's first."""
        first = self.event(1, "Barrow Deeps 10 Man", "22-12-2026", 40, tanks=2)
        second = self.event(2, "Hyjal 20 Man", "24-12-2026", 40, tanks=3)
        first["signUps"] = first["signUps"][:6] + first["signUps"][6:10]
        mages = [s for s in second["signUps"] if s["specName"] == "Fire"]
        others = [s for s in second["signUps"] if s["specName"] != "Fire"]
        firm = [s for s in mages if s["userId"] in {x["userId"] for x in first["signUps"]}]
        for s in firm:
            s["className"] = "Late"
        fresh = [s for s in mages if s not in firm][: 20 - len(others)]
        for s in fresh:
            s["className"] = "Tentative"
        second["signUps"] = [*others, *firm, *fresh]
        result, _ = self.solve_events([first, second])
        hyjal = next(r for r in result["rosters"] if r["raid_type"] == "20")
        seated = {m["player_id"] for m in hyjal["members"]}
        self.assertTrue(firm)
        self.assertLessEqual({s["userId"] for s in firm}, seated)
        self.assertLess(sum(s["userId"] in seated for s in fresh), len(fresh))


class PartyGrouping(unittest.TestCase):
    """Tanks stand with melee, healers with ranged; the raid as a whole stays mixed."""

    def players(self, kinds):
        rows = [row(i, *kind, n1_10="yes") for i, kind in enumerate(kinds)]
        c = config()
        return c, rows, rb.players_from_rows(rows, c["nights"], c["raids"])

    def test_who_is_out_of_place(self):
        _, _, players = self.players(
            [
                ("tank", "warrior", "protection"),
                ("dps", "rogue", "combat"),
                ("healer", "priest", "holy"),
                ("dps", "mage", "fire"),
                ("dps", "shaman", "enhancement"),
            ]
        )
        tank, rogue, healer, mage, shaman = [(p, p.role) for p in players]
        self.assertEqual(rb.out_of_place([tank, rogue, shaman]), 0)
        self.assertEqual(rb.out_of_place([healer, mage]), 0)
        self.assertEqual(rb.out_of_place([tank, rogue, shaman, mage]), 1)
        self.assertEqual(rb.out_of_place([tank, rogue, healer, mage]), 2)
        self.assertEqual(rb.out_of_place([]), 0)

    def test_devotion_aura_only_counts_for_tanks(self):
        data = json.loads((ROOT / "config" / "buffs.json").read_text())
        aura = [b for b in data["group_buffs"] if b["name"] == "Devotion Aura"]
        _, _, players = self.players(
            [
                ("dps", "paladin", "retribution"),
                ("dps", "rogue", "combat"),
                ("tank", "warrior", "protection"),
                ("tank", "paladin", "protection"),
            ]
        )
        ret, rogue, tank, paladin = [(p, p.role) for p in players]
        self.assertEqual(rb.party_effects([ret, rogue], aura, 1)[0], 0)
        self.assertEqual(rb.party_effects([ret, rogue, tank], aura, 1)[0], 3)
        self.assertEqual(rb.party_effects([paladin, tank, rogue], aura, 1)[0], 6)

    def test_schedule_groups_parties_and_mixes_the_raid(self):
        kinds = [
            ("tank", "warrior", "protection"),
            ("tank", "druid", "feral"),
            ("healer", "priest", "holy"),
            ("healer", "shaman", "restoration"),
        ]
        kinds += [("dps", "rogue", "combat")] * 5 + [("dps", "mage", "fire")] * 5
        c, rows, players = self.players(kinds)
        c["solver"].update(time_limit_seconds=6, num_workers=2, absolute_gap_points=0)
        result = rb.solve(players, c, [], [])
        self.assertEqual(
            {k: rb.dps_mix(result["slots"]["n1", "10"])[k] for k in ("melee", "ranged")},
            {"melee": 3, "ranged": 3},
        )
        parties = [m for m in result["groups"]["n1", "10"].values() if m]
        self.assertEqual([rb.out_of_place(m) for m in parties], [0, 0])
        output = serialize_result(rb, players, result, c, [], [], [], "", {})
        editor = RosterEditor(
            dict(output, planning_rows=rows, planning_buffs={"buffs": [], "group_buffs": []}),
            dict(config=c),
        )
        self.assertEqual(editor.current["score"], result["solver_stats"]["score"])
        # Swapping a rogue and a mage puts one player out of place in each party.
        where = {editor.by_id[p].cls: (k, p) for k, ms in editor.layout.items() for p, _ in ms}
        (melee, rogue), (ranged, mage) = where["rogue"], where["mage"]
        editor.move(rogue, melee, ranged, mage)
        self.assertEqual(editor.current["points"]["party_grouping"], -40)
        self.assertEqual(sum(points for points, _ in editor.log[-1][2]), -40)
        self.assertIn("mixes tanks/melee", editor.log[-1][2][0][1])


if __name__ == "__main__":
    unittest.main()
