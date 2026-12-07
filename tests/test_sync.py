import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from openms_email_sync import emailoctopus, healthcheck, http, main, tally
from openms_email_sync.main import Config, run

from fakes import OPTIN, QUESTIONS, FakeAPI, submission


def make_cfg(state_path, **over):
    base = dict(
        tally_api_key="t",
        tally_form_id="pbV6Qq",
        optin_field=OPTIN,
        name_field="Name",
        email_field="Email",
        eo_api_key="e",
        eo_list_id="list-1",
        start_date=datetime(2026, 12, 4, tzinfo=timezone.utc),
        state_path=state_path,
        dry_run=False,
        healthcheck_url="",
    )
    base.update(over)
    return Config(**base)


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "last_run.json")

    def tearDown(self):
        self.tmp.cleanup()

    def read_state(self):
        with open(self.state) as fh:
            return json.load(fh)

    def test_first_run_respects_start_date_and_optin(self):
        api = FakeAPI([
            submission("OLD", "2026-12-01T10:00:00.000Z"),
            submission("A", "2026-12-04T09:00:00.000Z", name="Jane Doe"),
            submission("B", "2026-12-05T09:00:00.000Z", optin=False),
            submission("C", "2026-12-06T09:00:00.000Z", name="Ada"),
        ])
        result = run(make_cfg(self.state), req=api)
        self.assertEqual((result.seen, result.opted_in, result.created), (3, 2, 2))
        emails = sorted(p["email_address"] for p in api.puts)
        self.assertEqual(emails, ["a@example.org", "c@example.org"])
        ada = next(p for p in api.puts if p["email_address"] == "c@example.org")
        self.assertEqual(ada["fields"], {"FirstName": "Ada"})  # no empty LastName sent
        self.assertEqual(ada["status"], "subscribed")
        self.assertEqual(self.read_state()["last_submitted_at"], "2026-12-06T09:00:00.000Z")

    def test_second_run_only_processes_newer(self):
        subs = [submission("A", "2026-12-05T09:00:00.000Z")]
        run(make_cfg(self.state), req=FakeAPI(subs))
        subs.append(submission("B", "2026-12-06T09:00:00.000Z"))
        api = FakeAPI(subs)
        result = run(make_cfg(self.state), req=api)
        self.assertEqual(result.created, 1)
        self.assertEqual([p["email_address"] for p in api.puts], ["b@example.org"])

    def test_same_timestamp_not_reprocessed_but_sibling_is(self):
        ts = "2026-12-05T09:00:00.000Z"
        run(make_cfg(self.state), req=FakeAPI([submission("A", ts)]))
        api = FakeAPI([submission("A", ts), submission("B", ts)])
        run(make_cfg(self.state), req=api)
        self.assertEqual([p["email_address"] for p in api.puts], ["b@example.org"])
        self.assertEqual(self.read_state()["ids_at_last"], ["A", "B"])

    def test_nothing_new_leaves_checkpoint_alone(self):
        run(make_cfg(self.state), req=FakeAPI([submission("A", "2026-12-05T09:00:00.000Z")]))
        before = self.read_state()
        result = run(make_cfg(self.state), req=FakeAPI([submission("A", "2026-12-05T09:00:00.000Z")]))
        self.assertEqual(result.seen, 0)
        self.assertEqual(self.read_state()["last_submitted_at"], before["last_submitted_at"])

    def test_pagination_reads_all_pages(self):
        subs = [submission(f"S{i}", f"2026-12-05T09:0{i}:00.000Z") for i in range(5)]
        api = FakeAPI(subs, page_size=2)
        result = run(make_cfg(self.state), req=api)
        self.assertEqual(result.created, 5)
        self.assertEqual(sum(1 for m, u in api.calls if "tally" in u), 3)

    def test_unsubscribed_contact_is_never_resubscribed(self):
        md5 = emailoctopus.contact_id("a@example.org")
        api = FakeAPI([submission("A", "2026-12-05T09:00:00.000Z")], contacts={md5: "unsubscribed"})
        result = run(make_cfg(self.state), req=api)
        self.assertEqual(result.skipped_unsubscribed, 1)
        self.assertEqual(api.puts, [])

    def test_existing_contact_counts_as_updated(self):
        md5 = emailoctopus.contact_id("A@Example.org")
        api = FakeAPI([submission("A", "2026-12-05T09:00:00.000Z")], contacts={md5: "subscribed"})
        self.assertEqual(run(make_cfg(self.state), req=api).updated, 1)

    def test_transient_failure_does_not_advance_checkpoint(self):
        api = FakeAPI([submission("A", "2026-12-05T09:00:00.000Z")])

        def broken(method, url, **kw):
            if "emailoctopus" in url and method == "PUT":
                return 503, None
            return api(method, url, **kw)

        with self.assertRaises(emailoctopus.EmailOctopusError):
            run(make_cfg(self.state), req=broken)
        self.assertFalse(os.path.exists(self.state))

    def test_rejected_contact_is_reported_but_does_not_block(self):
        api = FakeAPI(
            [submission("A", "2026-12-05T09:00:00.000Z"), submission("B", "2026-12-05T10:00:00.000Z")],
            put_status={"a@example.org": 422},
        )
        result = run(make_cfg(self.state), req=api)
        self.assertEqual(result.created, 1)
        self.assertEqual([sid for sid, _ in result.rejected], ["A"])
        self.assertNotIn("a@example.org", result.rejected[0][1])  # no PII in messages
        self.assertTrue(os.path.exists(self.state))

    def test_missing_email_is_skipped(self):
        api = FakeAPI([submission("A", "2026-12-05T09:00:00.000Z", email="")])
        result = run(make_cfg(self.state), req=api)
        self.assertEqual(result.skipped_no_email, 1)
        self.assertEqual(api.puts, [])

    def test_unwritable_state_fails_before_any_request(self):
        api = FakeAPI([submission("A", "2026-12-05T09:00:00.000Z")])
        with mock.patch("tempfile.mkstemp", side_effect=PermissionError(13, "Permission denied")):
            with self.assertRaises(PermissionError) as ctx:
                run(make_cfg(self.state), req=api)
        self.assertIn("chown 10001", str(ctx.exception))
        self.assertEqual(api.calls, [])

    def test_dry_run_writes_nothing(self):
        api = FakeAPI([submission("A", "2026-12-05T09:00:00.000Z")])
        result = run(make_cfg(self.state, dry_run=True), req=api)
        self.assertEqual(result.opted_in, 1)
        self.assertFalse(any("emailoctopus" in u for _, u in api.calls))
        self.assertFalse(os.path.exists(self.state))

    def test_missing_optin_question_fails_loudly(self):
        questions = [q for q in QUESTIONS if q["id"] != "qNews"]
        api = FakeAPI([submission("A", "2026-12-05T09:00:00.000Z")], questions=questions)
        with self.assertRaises(tally.TallyError):
            run(make_cfg(self.state), req=api)

    def test_debug_log_has_no_personal_data(self):
        api = FakeAPI([submission("A", "2026-12-05T09:00:00.000Z", name="Secret Person")])
        with self.assertLogs("openms_email_sync", level="DEBUG") as logs:
            run(make_cfg(self.state, dry_run=True), req=api)
        text = "\n".join(logs.output)
        self.assertIn("submission A", text)
        self.assertIn("'qNews': ['']", text)  # choice answers shown raw
        self.assertIn("'qName': '<str>'", text)  # free text only as a type
        self.assertNotIn("Secret", text)
        self.assertNotIn("@example.org", text)

    def test_inspect_prints_no_personal_data(self):
        api = FakeAPI([submission("A", "2026-12-05T09:00:00.000Z", name="Secret Person")])
        out = io.StringIO()
        main.inspect(make_cfg(self.state), req=api, out=out)
        text = out.getvalue()
        self.assertIn("opted in: 1", text)
        self.assertNotIn("Secret", text)
        self.assertNotIn("@example.org", text)


class OptInShapeTests(unittest.TestCase):
    def fm(self, title, options, label=OPTIN):
        q = [{"id": "YZ8v4z", "type": "CHECKBOXES", "title": title,
              "fields": [{"title": o} for o in options]}]
        return tally.FieldMap(q, optin_label=label, name_label="Name", email_label="Email")

    def test_single_option_by_title(self):
        single = self.fm(OPTIN, [""])
        self.assertEqual(single.optin, [("YZ8v4z", "single")])
        for checked in ([""], ["anything"], True, "true", "x"):
            self.assertTrue(single.is_opted_in({"YZ8v4z": checked}), checked)
        for unchecked in ([], False, "", "false", None):
            self.assertFalse(single.is_opted_in({"YZ8v4z": unchecked}), unchecked)
        self.assertFalse(single.is_opted_in({}))

    def test_real_tally_answer_shape(self):
        # Confirmed on the live form 2026-12-07: the answer is a list holding the option text.
        single = self.fm(OPTIN, [""])
        self.assertTrue(single.is_opted_in({"YZ8v4z": ["Sign Me Up for the OpenMS Newsletter"]}))
        self.assertFalse(single.is_opted_in({"dYr19D": ["Please Reach Out to Me via Email"]}))

    def test_single_option_by_id(self):
        by_id = self.fm(None, [""], label="YZ8v4z")
        self.assertEqual(by_id.optin, [("YZ8v4z", "single")])
        self.assertTrue(by_id.is_opted_in({"YZ8v4z": [""]}))

    def test_id_on_multi_option_question_is_refused(self):
        with self.assertRaises(tally.TallyError):
            self.fm("Interests", ["A", "B"], label="YZ8v4z").check()

    def test_multi_option_by_option_text(self):
        group = self.fm("Preferences", ["Sign me up", "Other"], label="Sign me up")
        self.assertEqual(group.optin, [("YZ8v4z", "option")])
        self.assertTrue(group.is_opted_in({"YZ8v4z": ["sign me  UP"]}))
        self.assertFalse(group.is_opted_in({"YZ8v4z": ["Other"]}))
        self.assertFalse(group.is_opted_in({"YZ8v4z": "yes"}))

    def test_untitled_question_does_not_match_none(self):
        self.assertEqual(self.fm(None, [""], label="None").optin, [])


class ConfigTests(unittest.TestCase):
    def test_requires_keys_unless_dry_run(self):
        with self.assertRaises(main.ConfigError):
            Config.from_env({"TALLY_API_KEY": "t"})
        cfg = Config.from_env({"TALLY_API_KEY": "t", "DRY_RUN": "true"})
        self.assertEqual(cfg.start_date, datetime(2026, 12, 4, tzinfo=timezone.utc))
        self.assertEqual(cfg.tally_form_id, "pbV6Qq")

    def test_bad_start_date(self):
        with self.assertRaises(main.ConfigError):
            Config.from_env({"TALLY_API_KEY": "t", "DRY_RUN": "1", "START_DATE": "4 Dec"})


class HealthcheckTests(unittest.TestCase):
    def test_unset_url_is_noop(self):
        with mock.patch("urllib.request.urlopen") as op:
            healthcheck.ping("", "fail", "x")
            op.assert_not_called()

    def test_suffixes(self):
        with mock.patch("urllib.request.urlopen") as op:
            for kind, suffix in (("start", "/start"), ("success", ""), ("fail", "/fail")):
                healthcheck.ping("https://hc-ping.com/abc/", kind, "m")
                self.assertEqual(op.call_args[0][0].full_url, "https://hc-ping.com/abc" + suffix)

    def test_network_error_is_swallowed(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")), \
             mock.patch.object(healthcheck, "_sleep"):
            healthcheck.ping("https://hc-ping.com/abc", "success")  # must not raise


class MainExitCodeTests(unittest.TestCase):
    def test_failure_pings_fail_and_exits_1(self):
        env = {"TALLY_API_KEY": "t", "EMAILOCTOPUS_API_KEY": "e", "EMAILOCTOPUS_LIST_ID": "l",
               "HEALTHCHECK_URL": "https://hc-ping.com/x", "STATE_PATH": "/nonexistent/x.json"}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(main, "run", side_effect=tally.TallyError("HTTP 401")), \
             mock.patch.object(healthcheck, "ping") as ping:
            self.assertEqual(main.main([]), main.EXIT_FAILED)
        self.assertEqual([c.args[1] for c in ping.call_args_list], ["start", "fail"])


class HttpRetryTests(unittest.TestCase):
    def test_retries_then_returns_status(self):
        import urllib.error

        err = urllib.error.HTTPError("https://x", 503, "busy", {}, io.BytesIO(b""))
        with mock.patch("urllib.request.urlopen", side_effect=err) as op, \
             mock.patch.object(http, "_sleep"):
            status, _ = http.request("GET", "https://api.example.org/x", retries=2)
        self.assertEqual(status, 503)
        self.assertEqual(op.call_count, 3)


if __name__ == "__main__":
    unittest.main()
