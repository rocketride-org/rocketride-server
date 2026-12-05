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
