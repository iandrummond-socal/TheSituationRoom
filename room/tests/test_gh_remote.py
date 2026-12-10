"""P46-5 (b): room/gh_remote.py, the product's four `gh` calls, with gh stubbed. No gh is run, no network, no credential read.

    python -m unittest room.tests.test_gh_remote
"""
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from room import gh_remote

EXE = "C:/stub/gh.exe"
SECRET = "ghp_" + "a" * 36
OTHER = "ghp_" + "b" * 36
ACCOUNT = "acme-spec"      # a test-local login: the product itself carries no account
TOKEN_ARGV = [EXE, "auth", "token", "--hostname", "github.com", "--user", ACCOUNT]


def done(stdout="", stderr="", code=0):
    return types.SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


class Stub:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer


def gh(*answers, env=None, which=lambda name: EXE):
    stub = Stub(*answers)
    return gh_remote.Gh(run=stub, which=which, env={"PATH": "x"} if env is None else env, cwd="C:/neutral"), stub


class Argv(unittest.TestCase):
    def test_each_call_is_the_exact_list_argv_with_no_shell_stdin_or_repo_cwd(self):
        client, stub = gh(done("octo\n"), done("User\n"), done(None, "Could not resolve to a Repository", 1), done("https://github.com/acme/widgets\n"))
        client.login()
        client.owner_type("acme")
        client.view("acme", "widgets")
        client.create("acme", "widgets", "c0ffee0123456789")
        self.assertEqual([argv for argv, _ in stub.calls], [
            [EXE, "api", "--hostname", "github.com", "user", "--jq", ".login"],
            [EXE, "api", "--hostname", "github.com", "users/acme", "--jq", ".type"],
            [EXE, "repo", "view", "acme/widgets", "--json", "nameWithOwner,description,isEmpty,visibility"],
            [EXE, "repo", "create", "acme/widgets", "--private", "--description", "TSaR create c0ffee0123456789"]])
        for _, kw in stub.calls:
            self.assertIs(kw["shell"], False)
            self.assertEqual((kw["stdin"], kw["cwd"], kw["timeout"]), (subprocess.DEVNULL, "C:/neutral", 30))
            self.assertTrue(kw["capture_output"] and kw["text"])
            self.assertEqual({key: kw["env"][key] for key in gh_remote.QUIET}, gh_remote.QUIET)
            self.assertEqual((kw["encoding"], kw["errors"]), ("utf-8", "replace"))        # not the console's code page: a non-ASCII answer must not break the read

    def test_every_call_is_pinned_to_github_com_over_an_inherited_gh_host(self):
        client, stub = gh(done("octo"), done("", "HTTP 404", 1), done(), env={"PATH": "x", "GH_HOST": "ghe.corp.example"})
        client.login()
        client.view("acme", "widgets")
        client.create("acme", "widgets", "c0ffee0123456789")
        self.assertEqual([kw["env"]["GH_HOST"] for _, kw in stub.calls], ["github.com"] * 3)

    def test_create_never_carries_a_flag_that_touches_the_checkout_or_widens_the_repo(self):
        client, stub = gh(done())
        client.create("acme", "widgets", "c0ffee0123456789")
        argv = stub.calls[0][0]
        for flag in ("--source", "--clone", "--push", "--public", "--internal", "--template", "--license", "--gitignore", "--add-readme", "--remote"):
            self.assertNotIn(flag, argv)

    def test_the_step_adds_no_token_to_the_environment_and_names_only_the_source(self):
        client, stub = gh(done("octo"))
        client.login()
        self.assertNotIn("GH_TOKEN", stub.calls[0][1]["env"])
        self.assertEqual(gh_remote.credential_source(), "stored")

    def test_an_inherited_token_never_reaches_gh_so_the_config_dir_alone_decides_the_login(self):
        for names in (("GH_TOKEN",), ("GITHUB_TOKEN",), ("gh_token", "Github_Token"), ("GH_TOKEN", "GITHUB_TOKEN")):
            with self.subTest(names=names):
                client, stub = gh(done("octo"), done("User"), env={"PATH": "x", **{name: SECRET for name in names}})
                client.login()
                client.owner_type("acme")
                for _, kw in stub.calls:
                    self.assertEqual({key for key in kw["env"] if key.upper() in gh_remote.TOKEN_ENV}, set())
                    self.assertNotIn(SECRET, kw["env"].values())
                    self.assertEqual(kw["env"]["PATH"], "x")

    def test_a_config_dir_is_pinned_on_every_call_over_an_inherited_one(self):
        stub = Stub(done("octo"), done("User"), done("", "HTTP 404", 1), done())
        folder = "C:/secret/gh"
        client = gh_remote.Gh(run=stub, which=lambda name: EXE, env={"PATH": "x", "GH_CONFIG_DIR": "C:/users/owner/.config/gh"}, cwd="C:/neutral",
                              config_dir=folder, token=lambda: SECRET)
        client.login()
        client.owner_type("acme")
        client.view("acme", "widgets")
        client.create("acme", "widgets", "c0ffee0123456789")
        self.assertEqual([kw["env"]["GH_CONFIG_DIR"] for _, kw in stub.calls], [folder] * 4)

    def test_no_config_dir_leaves_the_environment_as_it_was(self):
        client, stub = gh(done("octo"), env={"PATH": "x", "GH_CONFIG_DIR": "C:/elsewhere"})
        client.login()
        self.assertEqual(stub.calls[0][1]["env"]["GH_CONFIG_DIR"], "C:/elsewhere")
        client, stub = gh(done("octo"))
        client.login()
        self.assertNotIn("GH_CONFIG_DIR", stub.calls[0][1]["env"])

    def test_gh_saying_it_is_not_logged_in_or_the_credentials_are_bad_reads_as_not_logged_in_by_name(self):
        for stderr, code in (("To get started with GitHub CLI, please run:  gh auth login", 4), ("gh: Bad credentials (HTTP 401)", 1), ("HTTP 401: Unauthorized", 1)):
            client, _ = gh(done("", stderr, code))
            with self.assertRaises(gh_remote.GhError) as caught:
                client.login()
            self.assertEqual(caught.exception.name, "gh_not_logged_in")

    def test_the_stamp_is_the_description_text(self):
        self.assertEqual(gh_remote.stamp("abc"), "TSaR create abc")


class Router:
    """A gh stub that answers `gh auth token` from `token_answer` and every other call from `answers`, in the order they came."""

    def __init__(self, token_answer, *answers):
        self.token_answer, self.stub = token_answer, Stub(*answers)
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if argv[1:3] == ["auth", "token"]:
            if isinstance(self.token_answer, BaseException):
                raise self.token_answer
            return self.token_answer(len(self.calls)) if callable(self.token_answer) else self.token_answer
        return self.stub(argv, **kw)

    def gh_calls(self):
        return [call for call in self.calls if call[0][1:3] != ["auth", "token"]]


class Token(unittest.TestCase):
    """The product's token: gh's stored login for acme-spec, asked for before every call, handed to the gh child alone as GH_TOKEN,
    refused before the call's own process when gh has none or answers anything but a token."""

    def client(self, router, env=None, which=lambda name: EXE, **kw):
        kw.setdefault("account", ACCOUNT)
        return gh_remote.Gh(run=router, which=which, env={"PATH": "x"} if env is None else env, cwd="C:/neutral", config_dir="C:/secret/gh", **kw)

    def test_the_token_is_asked_for_by_exact_argv_with_no_token_in_the_environment_and_never_a_login_or_switch(self):
        router = Router(done(SECRET + "\r\n"), done("octo"))
        self.client(router, env={"PATH": "x", "GH_TOKEN": OTHER, "github_token": OTHER, "GH_CONFIG_DIR": "C:/owner"}).login()
        argv, kw = router.calls[0]
        self.assertEqual(argv, TOKEN_ARGV)
        self.assertEqual({key: value for key, value in kw["env"].items() if key.upper() in gh_remote.TOKEN_ENV}, {})
        self.assertEqual((kw["env"]["GH_CONFIG_DIR"], kw["env"]["GH_HOST"], kw["env"]["PATH"]), ("C:/secret/gh", "github.com", "x"))
        self.assertEqual((kw["cwd"], kw["shell"], kw["stdin"]), ("C:/neutral", False, subprocess.DEVNULL))
        for called, _ in router.calls:
            self.assertFalse({"login", "switch", "refresh", "setup-git", "--active", "--insecure-storage", "--with-token"} & set(called))

    def test_the_token_reaches_only_the_gh_child_env_as_gh_token_never_argv_or_the_parent_environment(self):
        parent = {"PATH": "x", "GH_TOKEN": OTHER}
        router = Router(done(SECRET), done("octo"), done("User"), done("", "HTTP 404", 1), done())
        client = self.client(router, env=parent)
        client.login()
        client.owner_type("acme")
        client.view("acme", "widgets")
        client.create("acme", "widgets", "c0ffee0123456789")
        calls = router.gh_calls()
        self.assertEqual(len(calls), 4)
        for argv, kw in calls:
            self.assertEqual({key: value for key, value in kw["env"].items() if key.upper() in gh_remote.TOKEN_ENV}, {"GH_TOKEN": SECRET})
        self.assertFalse(any(SECRET in part for argv, _ in router.calls for part in argv))
        self.assertEqual(parent, {"PATH": "x", "GH_TOKEN": OTHER})
        self.assertNotIn("GH_TOKEN", client.env)
        self.assertNotEqual(os.environ.get("GH_TOKEN"), SECRET)

    def test_the_token_is_asked_for_before_every_call_so_a_replaced_or_removed_login_is_seen_at_once(self):
        answers = iter((done(SECRET), done(OTHER), done("", "no token", 1)))
        router = Router(lambda n: next(answers), done("octo"))
        client = self.client(router)
        client.login()
        client.login()
        with self.assertRaises(gh_remote.GhError) as caught:
            client.login()
        self.assertEqual(caught.exception.name, "gh_not_logged_in")
        self.assertEqual([kw["env"]["GH_TOKEN"] for _, kw in router.gh_calls()], [SECRET, OTHER])
        self.assertEqual(len(router.gh_calls()), 2)

    def test_no_token_or_no_token_shaped_answer_refuses_before_the_calls_own_process_with_nothing_echoed(self):
        cases = {"nonzero": done("", f"no oauth token found for {OTHER}", 1), "nonzero with stdout": done(SECRET, "", 1), "empty": done(""), "blank": done(" \r\n"),
                 "words": done("not a token"), "two lines": done(SECRET + "\n" + OTHER), "short": done("ghp_abc"), "padded": done(SECRET + "x y"),
                 "none": done(None), "oversized": done("ghp_" + "a" * 300), "json": done('{"token": "%s"}' % SECRET)}
        for label, answer in cases.items():
            with self.subTest(case=label):
                router = Router(answer, done("octo"))
                client = self.client(router)
                for call in (lambda c: c.login(), lambda c: c.owner_type("a"), lambda c: c.view("a", "w"), lambda c: c.create("a", "w", "c0ffee0123456789")):
                    with self.assertRaises(gh_remote.GhError) as caught:
                        call(client)
                    self.assertEqual(caught.exception.name, "gh_not_logged_in")
                    for text in (SECRET, OTHER, "oauth", "token found"):
                        self.assertNotIn(text, str(caught.exception))
                self.assertEqual(router.gh_calls(), [])
                self.assertTrue(all(call[0] == TOKEN_ARGV for call in router.calls))

    def test_gh_missing_or_timing_out_while_asked_for_the_token_is_named_and_runs_nothing_else(self):
        router = Router(done(SECRET), done("octo"))
        with self.assertRaises(gh_remote.GhError) as caught:
            self.client(router, which=lambda name: None).login()
        self.assertEqual((caught.exception.name, router.calls), ("gh_missing", []))
        router = Router(subprocess.TimeoutExpired("gh", 30), done("octo"))
        with self.assertRaises(gh_remote.GhError) as caught:
            self.client(router).login()
        self.assertEqual((caught.exception.name, router.gh_calls()), ("gh_timeout", []))

    def test_a_bad_credentials_answer_is_not_logged_in_and_never_echoes_the_token(self):
        router = Router(done(SECRET), done("", f"gh: Bad credentials for {SECRET} (HTTP 401)", 1))
        with self.assertRaises(gh_remote.GhError) as caught:
            self.client(router).login()
        self.assertEqual((caught.exception.name, caught.exception.detail), ("gh_not_logged_in", "bad credentials"))
        self.assertNotIn(SECRET, str(caught.exception))

    def test_no_config_dir_means_no_token_asked_for_and_none_set(self):
        client, stub = gh(done("octo"))
        client.login()
        self.assertEqual(len(stub.calls), 1)
        self.assertNotIn("GH_TOKEN", stub.calls[0][1]["env"])

    def test_a_given_account_must_be_a_login(self):
        self.assertFalse(hasattr(gh_remote, "PRODUCT_ACCOUNT"))
        for bad in ("", 7, "a b", "--hostname", "x;y", "a" * 40):
            with self.assertRaises(ValueError):
                gh_remote.Gh(config_dir="C:/secret/gh", account=bad)

    def test_the_token_source_is_one_swappable_function_and_its_answer_is_checked_the_same(self):
        router = Router(done(SECRET), done("octo"))
        self.client(router, token=lambda: OTHER).login()
        self.assertEqual((router.calls[0][1]["env"]["GH_TOKEN"], len(router.calls)), (OTHER, 1))
        router = Router(done(SECRET), done("octo"))
        with self.assertRaises(gh_remote.GhError) as caught:
            self.client(router, token=lambda: "nope").login()
        self.assertEqual((caught.exception.name, router.calls), ("gh_not_logged_in", []))


class Account(unittest.TestCase):
    """P49-7: the product's account is the machine config's `gh_account`, else the login gh observes as active in the pinned folder."""

    def client(self, router, **kw):
        return gh_remote.Gh(run=router, which=lambda name: EXE, env={"PATH": "x", "GH_TOKEN": OTHER}, cwd="C:/neutral", config_dir="C:/secret/gh", **kw)

    def test_a_configured_account_is_the_one_asked_for_and_nothing_is_observed(self):
        router = Router(done(SECRET), done("octo"))
        self.client(router, account="acme-co").login()
        self.assertEqual(router.calls[0][0], TOKEN_ARGV[:-1] + ["acme-co"])
        self.assertEqual(len(router.calls), 2)

    def test_with_none_configured_the_observed_login_is_observed_once_with_no_token_and_then_asked_for(self):
        router = Router(done(SECRET), done("octo\n"), done("octo"))
        client = self.client(router)
        client.login()
        client.login()
        (argv, kw), token_call, third = router.calls[0], router.calls[1], router.calls[2]
        self.assertEqual(argv, [EXE, "api", "--hostname", "github.com", "user", "--jq", ".login"])
        self.assertEqual({key for key in kw["env"] if key.upper() in gh_remote.TOKEN_ENV}, set())     # the inherited GH_TOKEN is dropped too
        self.assertEqual((kw["env"]["GH_CONFIG_DIR"], kw["env"]["GH_HOST"], kw["cwd"], kw["shell"], kw["stdin"]), ("C:/secret/gh", "github.com", "C:/neutral", False, subprocess.DEVNULL))
        self.assertEqual(token_call[0], TOKEN_ARGV[:-1] + ["octo"])
        self.assertEqual(third[1]["env"]["GH_TOKEN"], SECRET)
        self.assertEqual([call[0][1] for call in router.calls], ["api", "auth", "api", "auth", "api"])     # observed once, the token asked for before each call

    def test_no_login_in_the_folder_refuses_by_name_before_any_token_is_asked_for(self):
        router = Router(done(SECRET), done("", "To get started with GitHub CLI, please run:  gh auth login", 4))
        with self.assertRaises(gh_remote.GhError) as caught:
            self.client(router).create("a", "w", "c0ffee0123456789")
        self.assertEqual(caught.exception.name, "gh_not_logged_in")
        self.assertEqual(len(router.calls), 1)

    def test_an_observed_login_that_could_read_as_a_flag_is_refused_and_never_reaches_argv(self):
        router = Router(done(SECRET), done("--hostname"))
        with self.assertRaises(gh_remote.GhError) as caught:
            self.client(router).login()
        self.assertEqual(caught.exception.name, "gh_read_failed")
        self.assertEqual(len(router.calls), 1)          # the observation alone: no `auth token --user --hostname` followed

    def test_the_factory_takes_the_account_from_the_machine_config_or_leaves_it_to_be_observed(self):
        for config, want in (({"gh_account": "acme-co"}, "acme-co"), ({}, None)):
            with mock.patch.object(gh_remote.machine_config, "load", return_value=config):
                client = gh_remote.product_gh("C:/neutral", "C:/secret/gh")
            self.assertEqual((client.account, client.cwd, client.env["GH_CONFIG_DIR"]), (want, "C:/neutral", "C:/secret/gh"))


class Reads(unittest.TestCase):
    def test_the_login_and_the_owner_type(self):
        client, _ = gh(done("Octo-Cat\n"), done("Organization\n"))
        self.assertEqual(client.login(), "Octo-Cat")
        self.assertEqual(client.owner_type("acme"), "Organization")

    def test_an_enterprise_managed_login_with_an_underscore_is_usable(self):
        client, _ = gh(done("octo_cat\n"))
        self.assertEqual(client.login(), "octo_cat")

    def test_an_unusable_answer_is_a_named_read_failure(self):
        for answer, call in ((done("two words"), lambda c: c.login()), (done(""), lambda c: c.login()), (done("Robot"), lambda c: c.owner_type("a"))):
            client, _ = gh(answer)
            with self.assertRaises(gh_remote.GhError) as caught:
                call(client)
            self.assertEqual(caught.exception.name, "gh_read_failed")

    def test_a_missing_repository_is_absent_not_an_error(self):
        for stderr in ("GraphQL: Could not resolve to a Repository with the name 'acme/widgets'. (repository)", "HTTP 404: Not Found"):
            client, _ = gh(done("", stderr, 1))
            self.assertIsNone(client.view("acme", "widgets"))

    def test_a_read_error_is_not_absent(self):
        client, _ = gh(done("", "HTTP 502: Bad Gateway", 1))
        with self.assertRaises(gh_remote.GhError) as caught:
            client.view("acme", "widgets")
        self.assertEqual((caught.exception.name, caught.exception.detail), ("gh_read_failed", "gh exited 1"))

    def test_a_found_repository_is_read_as_name_description_emptiness_and_visibility(self):
        body = '{"nameWithOwner": "Acme/Widgets", "description": "TSaR create c0ffee0123456789", "isEmpty": true, "visibility": "PRIVATE"}'
        client, _ = gh(done(body))
        self.assertEqual(client.view("acme", "widgets"), {"name": "acme/widgets", "description": "TSaR create c0ffee0123456789", "empty": True, "private": True})
        client, _ = gh(done('{"nameWithOwner": "a/w", "description": null, "isEmpty": false, "visibility": "PUBLIC"}'))
        self.assertEqual(client.view("a", "w"), {"name": "a/w", "description": "", "empty": False, "private": False})
        client, _ = gh(done('{"nameWithOwner": "a/w", "description": "Déjà vu ✓", "isEmpty": true, "visibility": "PRIVATE"}'))
        self.assertEqual(client.view("A", "W")["description"], "Déjà vu ✓")

    def test_a_repository_gh_followed_to_another_name_is_not_the_one_asked_for(self):
        """gh follows a rename or transfer: a reply for acme/gadgets must never be read as acme/widgets."""
        client, _ = gh(done('{"nameWithOwner": "acme/gadgets", "description": "", "isEmpty": true, "visibility": "PRIVATE"}'))
        with self.assertRaises(gh_remote.GhError) as caught:
            client.view("acme", "widgets")
        self.assertEqual((caught.exception.name, caught.exception.detail), ("gh_read_failed", "gh answered a different repository"))

    def test_an_unreadable_record_is_a_named_read_failure(self):
        for text in ("not json", "{}", '{"nameWithOwner": "a/w", "visibility": "PRIVATE"}'):
            client, _ = gh(done(text))
            with self.assertRaises(gh_remote.GhError) as caught:
                client.view("a", "w")
            self.assertEqual(caught.exception.name, "gh_read_failed")


class Failures(unittest.TestCase):
    def raised(self, client, call):
        with self.assertRaises(gh_remote.GhError) as caught:
            call(client)
        return caught.exception

    def test_gh_missing_by_path_and_by_start_failure(self):
        client, _ = gh(done(), which=lambda name: None)
        self.assertEqual(self.raised(client, lambda c: c.login()).name, "gh_missing")
        client, _ = gh(FileNotFoundError("gh"))
        error = self.raised(client, lambda c: c.login())
        self.assertEqual(error.name, "gh_missing")
        self.assertNotIn("gh.exe", str(error))

    def test_not_logged_in_is_named_for_a_read_and_for_a_create(self):
        client, _ = gh(done("", "You are not logged into any GitHub hosts. To log in, run: gh auth login", 1))
        self.assertEqual(self.raised(client, lambda c: c.login()).name, "gh_not_logged_in")
        self.assertEqual(self.raised(client, lambda c: c.create("a", "w", "c0ffee0123456789")).name, "gh_not_logged_in")

    def test_each_create_failure_has_its_name_and_a_fixed_phrase_never_raw_stderr(self):
        cases = (("GraphQL: Name already exists on this account (createRepository)", "name_taken"), ("HTTP 403: Resource not accessible by personal access token", "permission_denied"),
                 ("API rate limit exceeded for user", "rate_limited"), ("something nobody listed C:\\Users\\sample\\secret", "create_failed"))
        for stderr, name in cases:
            client, _ = gh(done("", stderr, 1))
            error = self.raised(client, lambda c: c.create("a", "w", "c0ffee0123456789"))
            self.assertEqual(error.name, name)
            self.assertNotIn("Users", str(error))
            self.assertNotIn("secret", str(error))
        self.assertEqual(error.detail, "gh exited 1")

    def test_a_token_shaped_string_never_reaches_the_error(self):
        client, _ = gh(done("", f"HTTP 403 for token {SECRET}", 1))
        error = self.raised(client, lambda c: c.create("a", "w", "c0ffee0123456789"))
        self.assertNotIn(SECRET, str(error))
        self.assertNotIn("ghp_", str(error))

    def test_a_timeout_is_named_and_is_not_a_failure_of_the_create_itself(self):
        client, _ = gh(subprocess.TimeoutExpired("gh", 30))
        self.assertEqual(self.raised(client, lambda c: c.create("a", "w", "c0ffee0123456789")).name, "gh_timeout")
        self.assertEqual(self.raised(client, lambda c: c.view("a", "w")).name, "gh_timeout")

    def test_every_error_name_is_in_the_published_list(self):
        for name in ("gh_missing", "gh_not_logged_in", "gh_timeout", "gh_read_failed", "name_taken", "permission_denied", "rate_limited", "create_failed"):
            self.assertIn(name, gh_remote.NAMES)


class CurrentWhich(unittest.TestCase):
    """P49-28: a gh installed after the host started is found from the registry PATH, and is run by its absolute path."""

    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)

    GH = "gh.exe" if os.name == "nt" else "gh"      # which() appends .exe only on Windows

    def folder(self, name, with_gh):
        path = os.path.join(self.root.name, name)
        os.mkdir(path)
        if with_gh:
            exe = os.path.join(path, self.GH)
            pathlib.Path(exe).touch()
            os.chmod(exe, 0o755)                    # and checks the execute bit only on POSIX
        return path

    def found(self, process_dir, registry_dirs):
        with mock.patch.dict(os.environ, {"PATH": process_dir}), mock.patch.object(gh_remote, "_registry_path", return_value=registry_dirs):
            return gh_remote.current_which("gh")

    def test_a_gh_added_after_start_is_found_and_the_child_runs_its_absolute_path(self):
        process, late = self.folder("process", False), self.folder("late", True)
        planted = os.path.join(late, self.GH)
        self.assertEqual(os.path.normcase(self.found(process, [late])), os.path.normcase(planted))
        stub = Stub(done("octo\n"))
        with mock.patch.dict(os.environ, {"PATH": process}), mock.patch.object(gh_remote, "_registry_path", return_value=[late]):
            self.assertEqual(gh_remote.Gh(run=stub, cwd="C:/neutral").login(), "octo")
        argv0 = stub.calls[0][0][0]
        self.assertTrue(os.path.isabs(argv0))
        self.assertEqual(os.path.normcase(argv0), os.path.normcase(planted))

    def test_a_missing_gh_still_refuses_by_name_and_runs_nothing(self):
        process, late = self.folder("process", False), self.folder("late", False)
        self.assertIsNone(self.found(process, [late]))
        self.assertIsNone(self.found(process, []))
        stub = Stub(done("octo\n"))
        with mock.patch.dict(os.environ, {"PATH": process}), mock.patch.object(gh_remote, "_registry_path", return_value=[late]):
            with self.assertRaises(gh_remote.GhError) as caught:
                gh_remote.Gh(run=stub, cwd="C:/neutral").login()
        self.assertEqual((caught.exception.name, stub.calls), ("gh_missing", []))

    def test_the_process_path_wins_over_a_different_gh_on_the_registry_path(self):
        process, late = self.folder("process", True), self.folder("late", True)
        self.assertEqual(os.path.normcase(self.found(process, [late])), os.path.normcase(os.path.join(process, self.GH)))
        self.assertEqual(os.path.normcase(self.found(process, [])), os.path.normcase(os.path.join(process, self.GH)))

    def test_a_relative_answer_from_which_is_made_absolute(self):
        with mock.patch.object(gh_remote.shutil, "which", return_value=os.path.join("rel", "gh.exe")):
            self.assertEqual(gh_remote.current_which("gh"), os.path.abspath(os.path.join("rel", "gh.exe")))

    @unittest.skipUnless(os.name == "nt", "Windows paths and separators")
    def test_the_registry_path_is_machine_then_user_expanded_absolute_only_and_survives_a_missing_key(self):
        values = {1: "C:\\machine;rel\\dir;;%P4928%\\bin", 2: OSError("no such key")}

        class Key:
            def __init__(self, value):
                self.value = value

            def __enter__(self):
                if isinstance(self.value, BaseException):
                    raise self.value
                return self

            def __exit__(self, *exc):
                return False

        fake = types.SimpleNamespace(HKEY_LOCAL_MACHINE=1, HKEY_CURRENT_USER=2, OpenKey=lambda hive, key: Key(values[hive]),
                                     QueryValueEx=lambda handle, name: (handle.value, 1))
        with mock.patch.dict(sys.modules, {"winreg": fake}), mock.patch.dict(os.environ, {"P4928": "D:\\expanded"}):
            self.assertEqual(gh_remote._registry_path(), ["C:\\machine", "D:\\expanded\\bin"])

    @unittest.skipUnless(os.name == "nt", "the registry PATH is a Windows thing")
    def test_the_real_registry_path_reads_without_raising(self):
        found = gh_remote._registry_path()
        self.assertIsInstance(found, list)
        self.assertTrue(all(isinstance(entry, str) and os.path.isabs(entry) for entry in found))


if __name__ == "__main__":
    unittest.main()
