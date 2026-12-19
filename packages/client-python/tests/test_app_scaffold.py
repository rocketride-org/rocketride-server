# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Regression tests for the scaffolded rsbuild config (#2455)."""

import json
import os
import re
import tempfile
import unittest
from unittest import mock

from dataclasses import replace

from rocketride._app_scaffold import (
    TEMPLATE_NAMES,
    TemplateVars,
    _missing_platform_tarballs,
    check_display_name,
    create_app_workspace,
    render_template,
)

VARS = TemplateVars(
    app_id='brandy',
    app_name='Brand Studio',
    module_id='brandy',
    port=3101,
    preview_url='http://localhost:5565/?appid=brandy&rrdev=1',
)


class TestScaffoldRsbuildConfig(unittest.TestCase):
    def test_errored_builds_are_never_emitted(self) -> None:
        """An errored build's hot update must never reach the preview.

        It disposes every module only the broken file imported, and the
        next fix-apply then dies silently (the frozen-preview bug).
        """
        for template in TEMPLATE_NAMES:
            files = dict(render_template(template, VARS))
            # Inside tools.rspack: rsbuild ignores a top-level optimization key
            self.assertRegex(
                files['rsbuild.config.mts'],
                re.compile(r'rspack: \{[^}]*optimization: \{ emitOnErrors: false \}'),
                template,
            )


class TestCreateAppWorkspaceFolder(unittest.TestCase):
    def test_scaffolds_under_apps_slug_ui(self) -> None:
        """The folder rule matches the TypeScript scaffold and the VS Code wizard: apps/<slug>-ui."""
        with tempfile.TemporaryDirectory() as ws:
            created = create_app_workspace(ws, 'clock', install=False)

            self.assertEqual(created['folder'], 'apps/clock-ui')
            self.assertEqual(created['appId'], 'clock')
            self.assertTrue(os.path.isfile(os.path.join(ws, 'apps', 'clock-ui', 'clock.rrapp')))
            self.assertFalse(os.path.exists(os.path.join(ws, 'apps', 'clock')))
            with open(os.path.join(ws, 'pnpm-workspace.yaml'), encoding='utf-8') as f:
                ws_yaml = f.read()
            self.assertRegex(ws_yaml, r"(?m)^allowBuilds:\n  core-js: false$")

    def test_stamps_a_working_copy_project_id_at_creation(self) -> None:
        """Like the TypeScript scaffold, the appManifest carries a projectId from creation."""
        with tempfile.TemporaryDirectory() as ws:
            create_app_workspace(ws, 'clock', install=False)

            with open(os.path.join(ws, 'apps', 'clock-ui', 'package.json'), encoding='utf-8') as f:
                pkg = json.load(f)
            self.assertRegex(pkg['appManifest']['projectId'], r'^[0-9a-f-]{36}$')

    def test_ignores_the_whole_env_family_but_the_template(self) -> None:
        """The workspace .gitignore covers every name the deploy pack refuses, re-including the three templates last."""
        with tempfile.TemporaryDirectory() as ws:
            create_app_workspace(ws, 'clock', install=False)

            with open(os.path.join(ws, '.gitignore'), encoding='utf-8') as f:
                lines = f.read().splitlines()
            for entry in ('.env', '.env.*', '*.env', '.envrc', '.flaskenv', '.rocketride/', *_TEMPLATE_REINCLUDES):
                self.assertIn(entry, lines)
            for entry in _TEMPLATE_REINCLUDES:
                self.assertGreater(lines.index(entry), lines.index('.env.*'))

    def test_a_env_star_file_keeps_its_template_re_include_last(self) -> None:
        """A .gitignore that already says ``.env*`` then ``!.env.example`` keeps every template un-ignored."""
        with tempfile.TemporaryDirectory() as ws:
            with open(os.path.join(ws, '.gitignore'), 'w', encoding='utf-8') as f:
                f.write('.env*\n!.env.example\n')

            create_app_workspace(ws, 'clock', install=False)

            _assert_templates_kept(self, ws)

    def test_ignores_every_refused_name_but_npmrc(self) -> None:
        """The new env and credentials names are ignored at every depth; a token-free .npmrc is not."""
        with tempfile.TemporaryDirectory() as ws:
            create_app_workspace(ws, 'clock', install=False)

            spec = _spec(ws)
            for name in ('.env-production', '.env_local', '.env~', '.dev.vars', '.netrc', 'apps/x/.netrc'):
                self.assertTrue(spec.match_file(name), name)
            self.assertFalse(spec.match_file('.npmrc'))

    def test_a_root_only_rule_gets_the_recursive_one_appended(self) -> None:
        """``/.env.*`` reaches the root alone: ``.env.*`` is appended and the user's line kept."""
        with tempfile.TemporaryDirectory() as ws:
            with open(os.path.join(ws, '.gitignore'), 'w', encoding='utf-8') as f:
                f.write('/.env.*\n')

            create_app_workspace(ws, 'clock', install=False)

            spec = _spec(ws)
            self.assertTrue(spec.match_file('apps/x/.env.local'))
            self.assertFalse(spec.match_file('apps/x/.env.sample'))

    def test_a_root_only_re_include_gets_the_unanchored_one_appended(self) -> None:
        """``!/.env.sample`` re-includes the root template alone: ``!.env.sample`` is appended."""
        with tempfile.TemporaryDirectory() as ws:
            wanted = (
                '.rocketride/\n.env\n.env.*\n*.env\n.env-*\n.env_*\n.env~*\n.envrc\n.flaskenv\n.dev.vars\n.netrc\n'
                '**/node_modules/\n**/dist/\n!.env.example\n!/.env.sample\n!.env.template\n'
            )
            with open(os.path.join(ws, '.gitignore'), 'w', encoding='utf-8') as f:
                f.write(wanted)

            create_app_workspace(ws, 'clock', install=False)

            with open(os.path.join(ws, '.gitignore'), encoding='utf-8') as f:
                self.assertEqual(f.read(), wanted + '!.env.sample\n')
            self.assertFalse(_spec(ws).match_file('apps/x/.env.sample'))


def _write_tarball(ws: str, *parts: str) -> None:
    """Put a stand-in vendored tarball at its well-known place under the workspace."""
    target = os.path.join(ws, '.rocketride', *parts)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, 'wb') as f:
        f.write(b'tgz')


class TestCreateAppWorkspaceInstall(unittest.TestCase):
    """The scaffold's ``pnpm install`` runs only when the app's platform tarballs are on disk."""

    def test_no_install_runs_while_the_platform_packages_are_not_vendored(self) -> None:
        """With no server the app's file: dependencies name absent tarballs: pnpm would fail, so it is not run."""
        lines: list[str] = []
        with tempfile.TemporaryDirectory() as ws, mock.patch('rocketride._app_scaffold.subprocess.run') as run:
            created = create_app_workspace(ws, 'clock', server_base_url=None, on_progress=lines.append)

        # The call count alone: a failure message carrying the call would print the whole environment
        self.assertEqual(run.call_count, 0)
        self.assertFalse(created['installed'])
        # The next step is said plainly: vendor through init, then install
        told = '\n'.join(lines)
        self.assertIn('.rocketride/client/rocketride.tgz', told)
        self.assertIn('.rocketride/shell/shell.tgz', told)
        self.assertIn('rocketride init', told)
        self.assertIn('pnpm install', told)

    def test_no_install_runs_while_only_the_client_package_is_missing(self) -> None:
        """A vendored shell alone still leaves the rocketride dependency dangling."""
        lines: list[str] = []
        with tempfile.TemporaryDirectory() as ws, mock.patch('rocketride._app_scaffold.subprocess.run') as run:
            _write_tarball(ws, 'shell', 'shell.tgz')
            create_app_workspace(ws, 'clock', server_base_url=None, on_progress=lines.append)

        self.assertEqual(run.call_count, 0)
        told = '\n'.join(lines)
        self.assertIn('.rocketride/client/rocketride.tgz', told)
        self.assertNotIn('.rocketride/shell/shell.tgz', told)

    def test_install_runs_when_both_tarballs_are_on_disk(self) -> None:
        """Tarballs vendored by an earlier init link without a server: the install runs."""
        with tempfile.TemporaryDirectory() as ws, mock.patch('rocketride._app_scaffold.subprocess.run') as run:
            run.return_value = mock.Mock(returncode=0)
            _write_tarball(ws, 'shell', 'shell.tgz')
            _write_tarball(ws, 'client', 'rocketride.tgz')
            created = create_app_workspace(ws, 'clock', server_base_url=None)

        run.assert_called_once()
        self.assertTrue(created['installed'])

    def test_install_runs_when_the_workspace_yaml_overrides_the_platform_packages(self) -> None:
        """The platform monorepo's own layout: its overrides link workspace packages, no tarball needed."""
        with tempfile.TemporaryDirectory() as ws, mock.patch('rocketride._app_scaffold.subprocess.run') as run:
            run.return_value = mock.Mock(returncode=0)
            with open(os.path.join(ws, 'pnpm-workspace.yaml'), 'w', encoding='utf-8') as f:
                f.write("packages:\n  - 'apps/*'\noverrides:\n  shell: 'workspace:*'\n  rocketride: 'workspace:*'\n")
            created = create_app_workspace(ws, 'clock', server_base_url=None)

        run.assert_called_once()
        self.assertTrue(created['installed'])

    def test_an_override_after_a_blank_line_or_a_comment_is_still_read(self) -> None:
        """The overrides block runs to the next top-level key, through blank lines and comments.

        Failed first: the block was read up to its first blank line, so ``rocketride`` below it
        was not seen, its tarball was reported missing and no install ran.
        """
        yaml = (
            "packages:\n  - 'apps/*'\noverrides:\n  shell: 'workspace:*'\n\n# the client\n"
            "  # links from the monorepo\n  rocketride: 'workspace:*'\ncatalog:\n  left: 1.0.0\n"
        )
        with tempfile.TemporaryDirectory() as ws, mock.patch('rocketride._app_scaffold.subprocess.run') as run:
            run.return_value = mock.Mock(returncode=0)
            with open(os.path.join(ws, 'pnpm-workspace.yaml'), 'w', encoding='utf-8') as f:
                f.write(yaml)
            created = create_app_workspace(ws, 'clock', server_base_url=None)

        run.assert_called_once()
        self.assertTrue(created['installed'])

    def test_an_entry_under_the_next_top_level_key_is_no_override(self) -> None:
        """Reading through blank lines stops at the next top-level key: its entries are not overrides."""
        yaml = "overrides:\n  shell: 'workspace:*'\n\ncatalog:\n  rocketride: 1.0.0\n"
        with tempfile.TemporaryDirectory() as ws:
            with open(os.path.join(ws, 'pnpm-workspace.yaml'), 'w', encoding='utf-8') as f:
                f.write(yaml)

            self.assertEqual(_missing_platform_tarballs(ws), ['.rocketride/client/rocketride.tgz'])

    def test_an_override_naming_the_vendored_tarball_still_needs_it(self) -> None:
        """An override whose value is the vendored tarball links nothing from elsewhere.

        Failed first: any override exempted its package, so the ``file:`` override the wiring
        writes hid the absent shell tarball and the list came back empty.
        """
        yaml = "overrides:\n  shell: 'file:.rocketride/shell/shell.tgz' # wired\n  rocketride: 'workspace:*'\n"
        with tempfile.TemporaryDirectory() as ws:
            with open(os.path.join(ws, 'pnpm-workspace.yaml'), 'w', encoding='utf-8') as f:
                f.write(yaml)

            self.assertEqual(_missing_platform_tarballs(ws), ['.rocketride/shell/shell.tgz'])

            # Once the tarball is on disk nothing is missing
            _write_tarball(ws, 'shell', 'shell.tgz')
            self.assertEqual(_missing_platform_tarballs(ws), [])

    def test_an_override_naming_another_file_needs_no_vendored_tarball(self) -> None:
        """A ``file:`` override pointing somewhere else is an independent target, like ``workspace:*``."""
        yaml = 'overrides: { shell: "file:../builds/shell.tgz", rocketride: \'workspace:*\' }\n'
        with tempfile.TemporaryDirectory() as ws:
            with open(os.path.join(ws, 'pnpm-workspace.yaml'), 'w', encoding='utf-8') as f:
                f.write(yaml)

            self.assertEqual(_missing_platform_tarballs(ws), [])

    def test_an_unreadable_workspace_yaml_is_a_warning_not_a_failed_create(self) -> None:
        """A pnpm-workspace.yaml that cannot be read leaves the created app, not installed.

        Failed first: the read raised out of the scaffold after the app's files were written
        (OSError), and a retry then refused the folder as already existing.
        """
        lines: list[str] = []
        with tempfile.TemporaryDirectory() as ws, mock.patch('rocketride._app_scaffold.subprocess.run') as run:
            # A folder by the yaml's name exists and cannot be opened as a file, on every platform
            os.makedirs(os.path.join(ws, 'pnpm-workspace.yaml'))
            created = create_app_workspace(ws, 'clock', server_base_url=None, on_progress=lines.append)

            self.assertTrue(os.path.isfile(os.path.join(ws, 'apps', 'clock-ui', 'package.json')))
        self.assertEqual(run.call_count, 0)
        self.assertEqual(created['appId'], 'clock')
        self.assertFalse(created['installed'])
        self.assertIn('warning: pnpm-workspace.yaml not read', '\n'.join(lines))

    def test_a_failed_install_preflight_is_a_warning_not_a_failed_create(self) -> None:
        """The missing-tarball check failing on the yaml leaves the created app, not installed.

        Failed first: the check ran outside every handler, so its OSError failed the whole
        create after the files were written. The check itself is replaced here: the yaml has
        to turn unreadable between the scaffold's own read and this one to reach it.
        """
        lines: list[str] = []
        refusal = PermissionError(13, 'Permission denied', 'pnpm-workspace.yaml')
        with (
            tempfile.TemporaryDirectory() as ws,
            mock.patch('rocketride._app_scaffold.subprocess.run') as run,
            mock.patch('rocketride._app_scaffold._missing_platform_tarballs', side_effect=refusal),
        ):
            created = create_app_workspace(ws, 'clock', server_base_url=None, on_progress=lines.append)

        self.assertEqual(run.call_count, 0)
        self.assertFalse(created['installed'])
        self.assertEqual(created['folder'], 'apps/clock-ui')
        told = '\n'.join(lines)
        self.assertIn('warning: pnpm install skipped', told)
        self.assertIn('Permission denied', told)


def _spec(ws: str):
    """The workspace .gitignore as git reads it (the packer's matcher)."""
    from pathspec.gitignore import GitIgnoreSpec

    with open(os.path.join(ws, '.gitignore'), encoding='utf-8') as f:
        return GitIgnoreSpec.from_lines(f.read().splitlines())


#: The re-includes of the three secret-free templates every appender writes last
_TEMPLATE_REINCLUDES = ('!.env.example', '!.env.sample', '!.env.template')


def _assert_templates_kept(case: unittest.TestCase, ws: str) -> None:
    """The workspace .gitignore, read by git's rules (the packer's matcher), keeps the templates and drops the env files."""
    from pathspec.gitignore import GitIgnoreSpec

    with open(os.path.join(ws, '.gitignore'), encoding='utf-8') as f:
        text = f.read()
    case.assertTrue(text.startswith('.env*\n!.env.example\n'), 'the user text is kept verbatim')
    spec = GitIgnoreSpec.from_lines(text.splitlines())
    for name in ('.env.example', '.env.sample', '.env.template'):
        case.assertFalse(spec.match_file(name), name)
    for name in ('.env', '.env.local', 'prod.env', '.envrc', '.flaskenv'):
        case.assertTrue(spec.match_file(name), name)


class TestEnsureGitignore(unittest.TestCase):
    """The provisioning appender (``rocketride_common.ensure_gitignore``) follows the scaffold's rule."""

    def test_re_includes_all_three_templates_after_the_env_family(self) -> None:
        from rocketride_common.provision import GITIGNORE_ENTRIES, ensure_gitignore

        with tempfile.TemporaryDirectory() as ws:
            self.assertTrue(ensure_gitignore(ws))

            with open(os.path.join(ws, '.gitignore'), encoding='utf-8') as f:
                self.assertEqual(f.read().splitlines(), list(GITIGNORE_ENTRIES))
            self.assertEqual(GITIGNORE_ENTRIES[-3:], _TEMPLATE_REINCLUDES)

    def test_a_env_star_file_keeps_its_template_re_include_last(self) -> None:
        from rocketride_common.provision import ensure_gitignore

        with tempfile.TemporaryDirectory() as ws:
            with open(os.path.join(ws, '.gitignore'), 'w', encoding='utf-8') as f:
                f.write('.env*\n!.env.example\n')

            self.assertTrue(ensure_gitignore(ws))

            _assert_templates_kept(self, ws)
            self.assertFalse(ensure_gitignore(ws))

    def test_ignores_every_refused_name_but_npmrc(self) -> None:
        from rocketride_common.provision import ensure_gitignore

        with tempfile.TemporaryDirectory() as ws:
            ensure_gitignore(ws)

            spec = _spec(ws)
            for name in ('.env-production', '.env_local', '.env~', '.dev.vars', '.netrc', 'apps/x/.dev.vars'):
                self.assertTrue(spec.match_file(name), name)
            self.assertFalse(spec.match_file('.npmrc'))

    def test_a_root_only_rule_or_re_include_never_stands_in(self) -> None:
        """``/.env.*`` and ``!/.env.sample`` reach the root alone: the unanchored lines are appended."""
        from rocketride_common.provision import ensure_gitignore

        with tempfile.TemporaryDirectory() as ws:
            with open(os.path.join(ws, '.gitignore'), 'w', encoding='utf-8') as f:
                f.write('/.env.*\n!/.env.sample\n')

            self.assertTrue(ensure_gitignore(ws))

            spec = _spec(ws)
            self.assertTrue(spec.match_file('apps/x/.env.local'))
            self.assertFalse(spec.match_file('apps/x/.env.sample'))


class TestScaffoldDisplayName(unittest.TestCase):
    """The display name lands in generated source, so it is checked, then escaped where it lands (as the TypeScript scaffold does)."""

    def test_refuses_a_name_outside_the_safe_set(self) -> None:
        for name in [
            '{eval(atob("YWxlcnQoMSk="))}',
            "x' + fetch('//evil.example') + '",
            '<img src=x onerror=alert(1)>',
            'a */ alert(1) /* b',
            'line\nbreak',
            '',
            '   ',
            'n' * 81,
        ]:
            with self.subTest(name=name):
                with self.assertRaisesRegex(
                    ValueError, r"isn't valid: use 1 to 80 letters, digits, spaces and - _ \. ' \( \) & , only\."
                ):
                    render_template('Blank', replace(VARS, app_name=name))
                with self.assertRaises(ValueError):
                    check_display_name(name)

    def test_escapes_an_allowed_name_where_it_lands(self) -> None:
        name = "Tom & Jerry's (Café), v2.0_beta-1"
        for template in TEMPLATE_NAMES:
            files = dict(render_template(template, replace(VARS, app_name=name)))
            self.assertIn("name: 'Tom & Jerry\\'s (Café), v2.0_beta-1',", files['src/AppDescriptor.ts'], template)
            self.assertIn(">Tom &amp; Jerry's (Café), v2.0_beta-1</", files['src/App.tsx'], template)
            self.assertIn(" * Tom & Jerry's (Café), v2.0_beta-1 — ", files['src/App.tsx'], template)
            self.assertEqual(json.loads(files['package.json'])['appManifest']['name'], name, template)
