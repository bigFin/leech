"""Tests for nix-report with native command and store graph fixtures."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location('nix_report', Path(__file__).with_name('nix-report.py'))
reporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reporter)


def store(number, name='fixture'):
    return f'/nix/store/{number:032d}-{name}'


def metadata(size, *references):
    return dict(narSize=size, references=list(references))


class FakeNix:
    """Serve path-info metadata with Nix's recursive and missing-path semantics."""

    def __init__(self, roots='', dead='', info=None, legacy=False):
        self.roots, self.dead, self.info, self.legacy = roots, dead, info or {}, legacy
        self.commands = []

    def __call__(self, command):
        self.commands.append(command)
        if command == ['nix-store', '--gc', '--print-roots']:
            stdout = self.roots
        elif command == ['nix-store', '--gc', '--print-dead']:
            stdout = self.dead
        elif command[:6] == ['nix', '--offline', '--extra-experimental-features', 'nix-command',
                             'path-info', '--json']:
            if self.legacy and '--json-format' in command:
                return subprocess.CompletedProcess(command, 1, '', "unrecognised flag '--json-format'")
            queue = [path for path in command if path.startswith('/')]
            data = {}
            while queue:
                path = queue.pop()
                if path in data:
                    continue
                data[path] = self.info.get(path)
                if '--recursive' in command and data[path]:
                    queue.extend(data[path]['references'])
            stdout = json.dumps(data if not self.legacy else [
                dict(path=path, **row) if row else dict(path=path, valid=False)
                for path, row in data.items()])
        else:
            raise AssertionError(f'Unexpected Nix command: {command}')
        return subprocess.CompletedProcess(command, 0, stdout, '')

    def collect(self):
        return reporter.collect(reporter.NixQueries(self))


class NixReportTests(unittest.TestCase):
    def test_profiles_other_roots_and_gc_sizes(self):
        current, old, other, smaller, shared, leaf, dead, lock = [store(n) for n in range(8)]
        with tempfile.TemporaryDirectory() as tmp:
            # Current selection deliberately is not the highest numbered link.
            profile = Path(tmp, 'custom')
            selected, rollback = f'{profile}-11-link', f'{profile}-12-link'
            profile.symlink_to(Path(selected).name)
            roots = (f'"{selected}" -> {current}\n{rollback} -> {old}\n'
                     f'"/run/current-system" -> {current}\n'
                     f'/proc/123/maps -> {current}\n/proc/123/maps -> {other}\n'
                     f'/some root -> with arrow -> {other}\n'
                     f'/some root -> with arrow -> {other}\n'
                     f'/small-result -> {smaller}\n')
            cli = FakeNix(roots, f'{dead}\n{lock}\n{dead}\n', {
                current: metadata(100, shared, current),  # Nix permits self references.
                old: metadata(200, shared, leaf),
                other: metadata(300, shared),
                smaller: metadata(5),
                shared: metadata(50),
                leaf: metadata(25),
                dead: metadata(900, shared),  # A dead path's live refs are not dead bytes.
            })
            result = cli.collect()
        self.assertEqual(result['root_count'], 7)
        self.assertEqual(result['other_roots'], [other, smaller])
        self.assertEqual([(row['generation'], row['status'], row['target'])
                          for row in result['profile_generations']],
                         [(12, 'old', old), (11, 'active', current)])
        current_data = result['root_targets'][current]
        self.assertEqual(set(current_data['aliases']), {'/run/current-system', selected, '/proc/123/maps'})
        self.assertEqual(current_data['aliases'][-1], '/proc/123/maps')
        self.assertEqual(current_data['closure_nar_bytes'], 150)
        self.assertEqual(current_data['shared_nar_bytes'], 50)
        self.assertEqual(current_data['unique_nar_bytes'], 100)
        self.assertEqual(result['root_targets'][old]['closure_nar_bytes'], 275)
        self.assertEqual(result['root_targets'][old]['unique_nar_bytes'], 225)
        self.assertEqual(result['gc']['eligible_nar_bytes'], 900)
        self.assertEqual(result['gc']['eligible_path_count'], 2)
        self.assertEqual(result['gc']['sized_path_count'], 1)
        self.assertEqual(result['gc']['paths'], [dict(path=dead, nar_bytes=900),
                                                 dict(path=lock, nar_bytes=None)])
        self.assertEqual(len(cli.commands), 4)
        self.assertEqual(set(cli.commands[2][-4:]), {current, old, other, smaller})
        self.assertIn('--recursive', cli.commands[2])
        self.assertNotIn('--recursive', cli.commands[3])
        self.assertNotIn('--all', cli.commands[2])

    def test_two_generations_can_alias_one_target(self):
        path, other = store(1), store(2)
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp, 'profile')
            profile.symlink_to('profile-4-link')
            fake = FakeNix(f'{profile}-4-link -> {path}\n{profile}-5-link -> {path}\n'
                           f'/result -> {other}\n', info={path: metadata(100), other: metadata(50)})
            report = fake.collect()
        self.assertEqual([row['status'] for row in report['profile_generations']], ['old', 'active'])
        self.assertEqual(report['root_targets'][path]['unique_nar_bytes'], 100)
        output = reporter.human(report)
        self.assertIn('same target: old', output)
        self.assertEqual(output.count('100 B'), 2)  # One row: total and unique columns.

    def test_unreadable_standard_profile_is_unknown_but_not_an_other_root(self):
        path = store(1)
        root = '/nix/var/nix/profiles/test-does-not-exist-1-link'
        with patch.dict(os.environ, NIX_STATE_DIR='/nix/var/nix'), \
                patch.object(os, 'readlink', side_effect=PermissionError):
            report = FakeNix(f'{root} -> {path}\n', info={path: metadata(7)}).collect()
        self.assertEqual(report['profile_generations'][0]['status'], 'unknown')
        self.assertEqual(report['other_roots'], [])

    def test_shared_paths_include_a_root_that_is_another_roots_dependency(self):
        a, b = store(1), store(2)
        data, missing = reporter.live_sizes({a: {'/a'}, b: {'/b'}}, {a: (10, [b]), b: (20, [])})
        self.assertFalse(missing)
        self.assertEqual(data[a]['shared_nar_bytes'], 20)
        self.assertEqual(data[b]['unique_nar_bytes'], 0)

    def test_incomplete_live_metadata_is_not_zero_and_next_read_recovers(self):
        a, b, ref = store(1), store(2), store(3)
        fake = FakeNix(f'/a -> {a}\n/b -> {b}\n', f'{a}\n',
                       {a: metadata(10, ref), b: metadata(20)})
        report = fake.collect()
        self.assertEqual(report['missing_live_paths'], [ref])
        self.assertEqual(report['other_roots'], [b, a])
        self.assertIsNone(report['root_targets'][a]['closure_nar_bytes'])
        self.assertEqual(report['root_targets'][b]['closure_nar_bytes'], 20)
        self.assertIsNone(report['root_targets'][b]['unique_nar_bytes'])
        self.assertIn('both live and dead', ' '.join(report['warnings']))
        fake.dead = ''
        fake.info[ref] = metadata(30)
        report = fake.collect()
        self.assertFalse(report['warnings'])
        self.assertEqual(report['other_roots'], [a, b])
        self.assertEqual(report['root_targets'][a]['unique_nar_bytes'], 40)

    def test_many_aliases_and_long_arguments_are_bounded(self):
        targets = [store(i, 'x' * 210) for i in range(1300)]
        roots = ''.join(f'/root/{i} -> {targets[i % len(targets)]}\n' for i in range(13000))
        cli = FakeNix(roots, info={path: metadata(1) for path in targets}, legacy=True)
        result = cli.collect()
        self.assertEqual(result['root_count'], 13000)
        self.assertEqual(len(result['root_targets']), 1300)
        calls = [call for call in cli.commands if call[0] == 'nix']
        self.assertLess(len(calls), 10)
        self.assertEqual(sum('--json-format' in call for call in calls), 1)
        queried = [path for call in calls[1:] for path in call if path.startswith('/')]
        self.assertEqual(sorted(queried), targets)
        for call in calls:
            paths = [path for path in call if path.startswith('/')]
            self.assertLessEqual(len(paths), reporter.BATCH_PATHS)
            self.assertLessEqual(sum(len(os.fsencode(path)) + 9 for path in paths), reporter.BATCH_BYTES)

    def test_default_and_full_text_limits(self):
        basename = 'dashboard-' + 'long-path-' * 12
        targets = [store(i) for i in range(120)]
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp, basename)
            profile.symlink_to(f'{basename}-1-link')
            roots = ''.join(f'{profile}-{i}-link -> {target}\n'
                            for i, target in enumerate(targets[:50]))
            roots += ''.join(f'/result-{basename}-{i}\u2028odd -> {target}\n'
                             for i, target in enumerate(targets[50:]))
            result = FakeNix(roots, f'{store(200)}\n', {path: metadata(1) for path in targets}).collect()
        brief = reporter.human(result).splitlines()
        full = reporter.human(result, True).splitlines()
        self.assertEqual(len(brief), 80)
        self.assertLessEqual(max(map(len, brief)), 85)
        self.assertTrue(any('active' in line and '1-link' in line for line in brief))
        self.assertTrue(any('more generations' in line for line in brief))
        self.assertTrue(any('more targets' in line for line in brief))
        self.assertGreater(len(full), 80)
        self.assertGreater(max(map(len, full)), 85)
        self.assertTrue(any(f'/result-{basename}-69\\u2028odd' in line for line in full))
        self.assertTrue(any(store(200) in line for line in full))
        self.assertFalse(any('more targets' in line for line in full))

    def test_quoted_roots_and_malformed_output(self):
        target = store(1)
        self.assertEqual(reporter.parse_roots(f'"/an \\"odd\\" \\\\ link" -> {target}\n'),
                         {target: {'/an "odd" \\ link'}})
        with self.assertRaises(reporter.ReportError):
            reporter.parse_roots('unexpected output')
        with self.assertRaises(reporter.ReportError):
            reporter.parse_path_info('{broken}')
        with self.assertRaises(reporter.ReportError):
            reporter.parse_path_info(json.dumps({target: metadata(True)}))

    def test_json_main_and_command_failure(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with patch.object(reporter, 'NixQueries', return_value=reporter.NixQueries(FakeNix())):
                self.assertEqual(reporter.main(['--json']), 0)
            failed = reporter.NixQueries(lambda cmd: subprocess.CompletedProcess(cmd, 1, '', 'denied'))
            with patch.object(reporter, 'NixQueries', return_value=failed):
                self.assertEqual(reporter.main(['--json']), 1)
        result = json.loads(out.getvalue())  # Failure never adds partial JSON to stdout.
        self.assertEqual(result['gc']['eligible_nar_bytes'], 0)
        self.assertIn('--print-roots: denied', err.getvalue())

    def test_default_failure_fits_the_gui(self):
        diagnostic = '\n'.join('x' * 200 for _ in range(90))
        err = io.StringIO()
        failed = reporter.NixQueries(lambda cmd: subprocess.CompletedProcess(cmd, 1, '', diagnostic))
        with contextlib.redirect_stderr(err), patch.object(reporter, 'NixQueries', return_value=failed):
            self.assertEqual(reporter.main([]), 1)
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 80)
        self.assertLessEqual(max(map(len, lines)), 85)


if __name__ == '__main__':
    unittest.main()
