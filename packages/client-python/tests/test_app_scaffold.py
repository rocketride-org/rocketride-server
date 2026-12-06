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

from dataclasses import replace

from rocketride._app_scaffold import (
    TEMPLATE_NAMES,
    TemplateVars,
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
